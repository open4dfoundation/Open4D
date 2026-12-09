"""A PyQt6 + pyqtgraph viewer for 4D sequences.

Built on PyQt6 and pyqtgraph, which unlike Open3D install on current Python —
Open3D publishes no wheels for 3.13.

Playback is a GL view with a transport bar underneath: play/pause, a frame
slider, and a readout. Mouse drag orbits, scroll zooms. Space toggles playback,
left/right step a frame, `r` restarts, `q` closes.

Shading is baked into vertex colors by `render_frames.shade` rather than left to
pyqtgraph's `shaded` shader, which lights from the camera and so flattens the
surface as the view moves.

Gaussian frames are drawn as splats by `_splats` -- projected covariance,
Gaussian falloff, back-to-front blending -- or as their centers where the
OpenGL context lacks instancing.

The scene and the window are built separately. `--save` wants a GL widget of an
exact size and no chrome; a widget that has never been shown reports its default
640x480 and renders at that aspect, so sizing it explicitly matters.
"""

from __future__ import annotations

from pathlib import Path
import tempfile

import numpy as np

from open4d._files import publish_file

from ._deps import require
from . import _frames as render_frames
from ._splats import splat_item


# Qt's application owns process-wide platform/OpenGL state. Keep it alive
# between standalone GIF calls and explicit-lifetime viewers instead of
# repeatedly destroying/recreating it as a temporary Scene goes out of scope.
_APPLICATION = None


def _application(QtWidgets):
    global _APPLICATION
    _APPLICATION = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    return _APPLICATION


def metrics_lines(frame, position: int, total: int, fps: float,
                  gaussians: str = "Gaussian splats") -> list[str]:
    """The few numbers worth showing while a sequence plays.

    `frame.frame_index` is the source's own numbering, which differs from the
    position in the list whenever --stride drops frames. ``gaussians`` says how
    a Gaussian frame was drawn, since a context may force the point fallback.
    """
    lines = [
        f"frame {position + 1}/{total}   (source #{frame.frame_index})",
        f"t {frame.timestamp:.3f}s   @{fps:g} fps",
        f"{len(frame.positions):,} verts",
    ]
    if frame.is_mesh:
        lines.append(f"{len(frame.triangles):,} tris")
    elif getattr(frame, "representation", None) == "gaussians":
        lines.append(gaussians)
    else:
        lines.append("point cloud")
    return lines


def _qt():
    """Import PyQt6 and pyqtgraph's GL module, or exit with the pip command."""
    QtWidgets = require("PyQt6.QtWidgets", "player")
    QtCore = require("PyQt6.QtCore", "player")
    gl = require("pyqtgraph.opengl", "player")
    return QtWidgets, QtCore, gl


def check_available(*, gif: bool = False) -> None:
    """Fail before geometry decoding when the requested backend is unavailable."""
    _qt()
    if gif:
        require("PIL.Image", "player")


def _mesh_shader():
    from copy import copy
    from pyqtgraph.opengl import shaders

    # Compiled programs belong to one GL context, not every open viewer.
    shader = copy(shaders.getShaderProgram(None))
    shader.prog = None
    return shader


def _check_current_context() -> None:
    """Reject Qt/PyOpenGL platform mismatches while Qt's context is current."""
    from OpenGL import contextdata, error

    try:
        contextdata.getContext()
    except error.Error as cause:
        raise RuntimeError(
            "Qt's current OpenGL context is unavailable to PyOpenGL. "
            "For EGL, set QT_XCB_GL_INTEGRATION=xcb_egl and "
            "PYOPENGL_PLATFORM=egl before importing OpenGL. For X11 GLX, "
            "use QT_XCB_GL_INTEGRATION=xcb_glx with its matching PyOpenGL platform."
        ) from cause


def _guarded_view(gl):
    class GuardedView(gl.GLViewWidget):
        def __init__(self, *args, **options):
            self._context_error = None
            super().__init__(*args, **options)

        def initializeGL(self):
            # Qt guarantees a current context here, including hidden GIF views.
            # Do not raise through a Qt virtual callback: record the error and
            # stop uploads/painting, then surface it through the Python caller.
            try:
                _check_current_context()
                super().initializeGL()
            except RuntimeError as error:
                # Keep text, not a traceback retaining the callback's view.
                self._context_error = str(error)

        def paintGL(self):
            if self._context_error is None:
                super().paintGL()

        def check_context(self):
            if self._context_error is not None:
                raise RuntimeError(self._context_error)

    return GuardedView


class Scene:
    """A GL view holding one sequence, with the frame it shows swappable."""

    def __init__(self, frames, args) -> None:
        QtWidgets, _QtCore, gl = _qt()
        from pyqtgraph import Vector

        # Qt refuses to build widgets before an application exists.
        self.application = _application(QtWidgets)
        self.frames = frames
        self.args = args
        self.index = 0
        self.gl = gl

        self.view = _guarded_view(gl)()
        self.view.setBackgroundColor(
            tuple(int(255 * channel) for channel in args.background)
        )

        # Stop at the first nonempty frame rather than decoding the whole sequence.
        first = frames[0]
        framing_frame = next((frame for frame in frames if len(frame.positions)), first)
        lower, upper = render_frames.bounds([framing_frame])
        center = (lower + upper) / 2.0
        span = float(np.max(upper - lower)) or 1.0
        # pyqtgraph keeps the orbit centre in opts and measures distance in world
        # units, so both have to be scaled to the subject, not the origin.
        self.view.opts["center"] = Vector(*(float(value) for value in center))
        self.view.setCameraPosition(
            distance=span * args.distance,
            elevation=args.elevation,
            azimuth=args.azimuth,
        )

        # Both item kinds exist from the start and visibility is switched per
        # frame, so a folder mixing meshes and point clouds still draws.
        self.mesh_item = gl.GLMeshItem(
            meshdata=self._mesh_data(first) if first.is_mesh else gl.MeshData(),
            shader=_mesh_shader(),
            smooth=False,
            drawFaces=True,
            drawEdges=args.wireframe,
            edgeColor=(0.2, 0.2, 0.25, 1.0),
        )
        self.point_item = gl.GLScatterPlotItem(
            pos=first.positions,
            color=self._colors(first),
            size=args.point_size,
            pxMode=True,
        )
        # pyqtgraph gives a scatter additive blending by default, which *adds*
        # colour to whatever is behind it. On a white background that saturates
        # to white and the points vanish entirely — correct-looking code drawing
        # nothing. Normal alpha blending works against any background.
        self.point_item.setGLOptions("translucent")
        self.splat_item = splat_item(gl)(point_size=args.point_size)
        self.view.addItem(self.mesh_item)
        self.view.addItem(self.point_item)
        self.view.addItem(self.splat_item)
        self.texture_item = None
        self.show_frame(0)

    def _colors(self, frame) -> np.ndarray:
        """Per-vertex RGBA, honouring the requested surface colour."""
        return render_frames.vertex_colors(
            frame, base=tuple(self.args.color), ambient=self.args.ambient
        )

    def _mesh_data(self, frame):
        return self.gl.MeshData(
            vertexes=frame.positions,
            faces=frame.triangles.astype(np.int32),
            vertexColors=self._colors(frame),
        )

    def show_frame(self, index: int):
        """Display a frame, wrapping the index, and return it."""
        self.view.check_context()
        self.index = index % len(self.frames)
        frame = self.frames[self.index]
        splats = frame.covariances is not None
        pixels = render_frames.texture_pixels(frame)
        if pixels is not None:
            if self.texture_item is None:
                from ._live_qt import _textured_item
                self.texture_item = _textured_item(self.gl)(frame, pixels, self.args)
                self.view.addItem(self.texture_item)
            else:
                self.texture_item.set_texture_data(frame, pixels)
        elif frame.is_mesh:
            self.mesh_item.setMeshData(meshdata=self._mesh_data(frame))
        elif splats:
            self.splat_item.set_frame(frame, base_color=tuple(self.args.color))
        else:
            self.point_item.setData(
                pos=frame.positions, color=self._colors(frame)
            )
        visible = bool(len(frame.positions))
        # A blank frame has no GPU draw. In particular, do not send zero-byte
        # scatter buffers through driver attribute setup merely to draw zero
        # vertices; the next populated frame switches the items back on.
        self.mesh_item.setVisible(visible and frame.is_mesh and pixels is None)
        if self.texture_item is not None:
            self.texture_item.setVisible(visible and pixels is not None)
        self.point_item.setVisible(visible and not frame.is_mesh and not splats)
        self.splat_item.setVisible(visible and splats)
        return frame

    def metrics(self) -> list[str]:
        return metrics_lines(self.frames[self.index], self.index, len(self.frames),
                             self.args.fps, self.splat_item.status)

    def close(self) -> None:
        """Release item/view cycles and buffers while this view's context is current."""
        if getattr(self, "_closed", False):
            return
        self._closed = True
        valid = self.view.isValid()
        if valid:
            self.view.makeCurrent()
        try:
            # pyqtgraph holds view -> items -> view references. Closing only
            # the widget leaves its native context awaiting arbitrary cyclic
            # GC, potentially while another viewer creates/renders a context.
            self.splat_item.dispose()
            if self.texture_item is not None:
                self.texture_item.dispose()
                self.texture_item = None
            self.view.clear()
            self.mesh_item = None
            self.point_item = None
            self.splat_item = None
        finally:
            if valid:
                self.view.doneCurrent()
        self.view.close()

    def grab(self, image_module):
        """Render the current frame and return it as a PIL image.

        The framebuffer comes back at the display's device pixel ratio, so it is
        scaled back down to the size that was asked for.
        """
        self.view.update()
        self.application.processEvents()
        image = self.view.grabFramebuffer()
        self.view.check_context()
        if image.isNull():
            raise RuntimeError(
                "Qt could not create an OpenGL framebuffer. Use a desktop "
                "session with OpenGL support; QT_QPA_PLATFORM=offscreen does "
                "not support this viewer."
            )
        image = image.convertToFormat(image.Format.Format_RGB888)
        width, height = image.width(), image.height()
        raw = image.constBits().asstring(height * image.bytesPerLine())
        # Rows are padded to a stride; crop the padding before reshaping.
        pixels = np.frombuffer(raw, dtype=np.uint8).reshape(
            height, image.bytesPerLine()
        )[:, :width * 3].reshape(height, width, 3)
        picture = image_module.fromarray(pixels.copy())
        target = (self.args.width, self.args.height)
        if picture.size != target:
            picture = picture.resize(target, image_module.LANCZOS)
        if not self.args.no_metrics:
            self._draw_metrics(picture)
        return picture

    def _draw_metrics(self, picture) -> None:
        """Burn the metrics into a captured frame.

        `grabFramebuffer` returns only the GL surface, so the window's overlay
        label is not in it — the text has to be drawn again here for a saved GIF
        to show the same numbers.
        """
        from PIL import ImageDraw, ImageFont

        lines = self.metrics()
        draw = ImageDraw.Draw(picture)
        try:
            font = ImageFont.truetype("Helvetica", 13)
        except OSError:
            # Pillow's built-in bitmap font is always available.
            font = ImageFont.load_default()
        for row, line in enumerate(lines):
            draw.text((12, 10 + 16 * row), line, fill=(70, 70, 78), font=font)


def play(frames, args) -> None:
    """Open the window and run until it is closed."""
    QtWidgets, QtCore, _gl = _qt()
    from PyQt6.QtGui import QKeySequence, QShortcut

    scene = Scene(frames, args)
    event_loop = QtCore.QEventLoop()
    errors = []

    class Window(QtWidgets.QMainWindow):
        def __init__(self) -> None:
            super().__init__()
            self.setWindowTitle(args.title)
            self.resize(args.width, args.height)
            if args.x is not None and args.y is not None:
                self.move(args.x, args.y)
            self.playing = True
            self.closed = False

            self.play_button = QtWidgets.QPushButton("Pause")
            self.play_button.setFixedWidth(80)
            self.play_button.clicked.connect(self.toggle)

            self.slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
            self.slider.setRange(0, len(frames) - 1)
            self.slider.valueChanged.connect(self.scrub)

            # Just the position, since the corner overlay carries the detail.
            self.readout = QtWidgets.QLabel()
            self.readout.setFixedWidth(70)
            self.readout.setAlignment(
                QtCore.Qt.AlignmentFlag.AlignRight
                | QtCore.Qt.AlignmentFlag.AlignVCenter
            )

            # A child of the GL widget, so it sits in the view's top-left corner
            # and stays there when the window is resized.
            self.metrics = QtWidgets.QLabel(scene.view)
            self.metrics.setVisible(not args.no_metrics)
            self.metrics.setStyleSheet(
                "color: rgb(70,70,78);"
                "background: rgba(255,255,255,170);"
                "padding: 6px 8px; border-radius: 4px;"
                "font-family: Menlo, Consolas, monospace; font-size: 11px;"
            )
            self.metrics.move(10, 10)

            transport = QtWidgets.QHBoxLayout()
            transport.addWidget(self.play_button)
            transport.addWidget(self.slider)
            transport.addWidget(self.readout)

            layout = QtWidgets.QVBoxLayout()
            layout.setContentsMargins(8, 8, 8, 8)
            layout.addWidget(scene.view, stretch=1)
            layout.addLayout(transport)
            central = QtWidgets.QWidget()
            central.setLayout(layout)
            self.setCentralWidget(central)

            # The focused OpenGL widget can consume key events before the window sees them.
            for key, action in (("Space", self.toggle), ("Q", self.close)):
                shortcut = QShortcut(QKeySequence(key), self)
                shortcut.setAutoRepeat(False)
                shortcut.activated.connect(action)

            self.timer = QtCore.QTimer(self)
            self.timer.timeout.connect(self.advance)
            self.timer.start(max(int(1000.0 / args.fps), 1))
            self.prefetch_timer = QtCore.QTimer(self)
            self.prefetch_timer.setSingleShot(True)
            self.prefetch_timer.timeout.connect(self.prefetch)
            self.refresh(0)

        def refresh(self, index: int) -> None:
            if self.closed:
                return
            try:
                scene.show_frame(index)
            except Exception as error:
                errors.append(error)
                self.close()
                return
            self.readout.setText(f"{scene.index + 1}/{len(frames)}")
            self.metrics.setText("\n".join(scene.metrics()))
            self.metrics.adjustSize()
            if self.slider.value() != scene.index:
                self.slider.blockSignals(True)
                self.slider.setValue(scene.index)
                self.slider.blockSignals(False)
            self.prefetch_timer.start(0)

        def prefetch(self) -> None:
            prefetch = getattr(frames, "prefetch", None)
            if not self.closed and callable(prefetch):
                try:
                    prefetch((scene.index + 1) % len(frames))
                except Exception as error:
                    errors.append(error)
                    self.close()

        def closeEvent(self, event) -> None:
            self.closed = True
            self.timer.stop()
            self.prefetch_timer.stop()
            event_loop.quit()
            super().closeEvent(event)

        def advance(self) -> None:
            if self.playing:
                self.refresh(scene.index + 1)

        def toggle(self) -> None:
            self.playing = not self.playing
            self.play_button.setText("Pause" if self.playing else "Play")

        def scrub(self, value: int) -> None:
            self.playing = False
            self.play_button.setText("Play")
            self.refresh(value)

        def keyPressEvent(self, event) -> None:
            key = event.key()
            if key == QtCore.Qt.Key.Key_Right:
                self.scrub((scene.index + 1) % len(frames))
            elif key == QtCore.Qt.Key.Key_Left:
                self.scrub((scene.index - 1) % len(frames))
            elif key == QtCore.Qt.Key.Key_R:
                self.playing = True
                self.play_button.setText("Pause")
                self.refresh(0)
            elif key == QtCore.Qt.Key.Key_Escape:
                self.close()
            else:
                super().keyPressEvent(event)

    window = Window()
    print(f"\nplaying {len(frames)} frames at {args.fps:g} fps — drag to orbit, "
          "scroll to zoom, space pauses, left/right step, q quits")
    try:
        if not window.closed:
            window.show()
            scene.view.check_context()
            event_loop.exec()
    finally:
        window.close()
        scene.close()
    if errors:
        raise errors[0]


def _gif_durations(count: int, fps: float) -> list[int]:
    if not 1 / 655.35 <= fps <= 100:
        raise ValueError("GIF frame durations must be between 0.01 and 655.35 seconds")
    # GIF stores whole centiseconds. Round frame boundaries to avoid clock drift.
    ticks = np.rint(np.arange(count + 1) * (100.0 / fps)).astype(np.int64)
    durations = (np.diff(ticks) * 10).tolist()
    return durations


def _save_gif(captured, output: Path, durations: list[int]) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".gif", delete=False) as file:
        temporary = Path(file.name)
    try:
        captured[0].save(
            temporary,
            save_all=True,
            append_images=captured[1:],
            duration=durations,
            loop=0,
            optimize=True,
        )
        publish_file(temporary, output, overwrite=True)
    finally:
        temporary.unlink(missing_ok=True)


def record(frames, args, output: Path) -> None:
    """Render every frame to an animated GIF, without opening a window."""
    image_module = require("PIL.Image", "player")
    if output.suffix.lower() != ".gif":
        raise ValueError(
            f"--save writes an animated .gif; got {output.suffix or 'no suffix'}"
        )

    durations = _gif_durations(len(frames), args.fps)
    scene = Scene(frames, args)
    try:
        scene.view.resize(args.width, args.height)
        scene.application.processEvents()
        captured = []
        for index in range(len(frames)):
            scene.show_frame(index)
            captured.append(scene.grab(image_module))
            print(f"\r  rendered {index + 1}/{len(frames)}", end="", flush=True)
        print()

        _save_gif(captured, output, durations)
    finally:
        scene.close()
    print(f"wrote {output} ({output.stat().st_size / 1e6:.2f} MB)")
