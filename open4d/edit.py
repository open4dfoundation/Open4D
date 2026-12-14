"""Trim sequences by time and crop them to a 3D box, before any codec.

`trim` and `crop` return lazy `open4d.Sequence` objects, so their result goes
to `open4d.encode`, `open4d.save`, frame-folder export or the viewer like any
other sequence. They follow the MPEG V-DMC test model's ``vdmcTrimCrop`` tool:
ffmpeg-style times, a half-open time window, and an inclusive box that keeps
whole triangles.
"""

from __future__ import annotations

import bisect
from collections.abc import Sequence as _ItemSequence
from dataclasses import dataclass, replace
import math
import re
from numbers import Real
import warnings

import numpy as np

from .core import (
    Dependency,
    DependencyMode,
    Frame,
    GaussianCloud,
    PointCloud,
    Sequence,
    TopologyMode,
    TriangleMesh,
)

__all__ = ["crop", "trim"]

# Boundary slack in units in the last place of the timeline's scale: absorbs
# the float error of ``ordinal / fps`` and of ``t - t[0]`` (a few ulps) while
# staying far below the gap between a frame and a microsecond bound at rates
# like 29.97 (about 3e-10 s near 1 s), including on epoch-based timestamps.
_ULPS = 8
_UNITS = {"s": 1_000_000, "ms": 1_000, "us": 1}
_CLOCK = re.compile(r"(?:([0-9]+):)?([0-9]+):([0-9]+)(?:\.([0-9]*))?")
_PLAIN = re.compile(r"([0-9]*)(?:\.([0-9]*))?(s|ms|us)?")
_RATIO = re.compile(r"([0-9]+)/([0-9]+)")
_DECIMAL = re.compile(r"[0-9]+(?:\.[0-9]*)?|\.[0-9]+")


def _real(value, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise TypeError(f"{name} must be a real number")
    try:
        result = float(value)
    except OverflowError as error:
        raise ValueError(f"{name} is too large") from error
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result


def _fraction_micro(digits: str | None, scale: int) -> int:
    # Truncate, as V-DMC does: 0.0000019 s is 1 us.
    return int(digits) * scale // 10 ** len(digits) if digits else 0


def parse_time(value: str | Real) -> float:
    """Seconds from an ffmpeg time: ``[HH:]MM:SS[.frac]`` or ``N[.frac][s|ms|us]``.

    Strings are truncated to whole microseconds. A real number is used as
    given, so ``ts[k] - ts[0]`` selects frame ``k`` exactly in `trim`.
    """
    if not isinstance(value, str):
        result = _real(value, "time")
        if result < 0:
            raise ValueError("time must not be negative")
        return result
    text = value.strip()
    clock = _CLOCK.fullmatch(text)
    if clock:
        hours, minutes, seconds, fraction = clock.groups()
        if int(minutes) >= 60 or int(seconds) >= 60:
            raise ValueError(f"invalid time {value!r}: minutes and seconds must be below 60")
        whole = (int(hours or 0) * 60 + int(minutes)) * 60 + int(seconds)
        micro = whole * 1_000_000 + _fraction_micro(fraction, 1_000_000)
    else:
        plain = _PLAIN.fullmatch(text)
        if not plain or not (plain.group(1) or plain.group(2)):
            raise ValueError(
                f"invalid time {value!r}; use [HH:]MM:SS[.frac] or seconds[.frac][s|ms|us]"
            )
        integer, fraction, unit = plain.groups()
        scale = _UNITS[unit or "s"]
        micro = int(integer or 0) * scale + _fraction_micro(fraction, scale)
    try:
        result = micro / 1_000_000
    except OverflowError:
        result = math.inf
    if not math.isfinite(result):
        raise ValueError(f"time {value!r} is too large")
    return result


def parse_rate(value: str | Real) -> float:
    """Frames per second from ``30``, ``29.97`` or ``30000/1001``."""
    if isinstance(value, str):
        text = value.strip()
        ratio = _RATIO.fullmatch(text)
        if ratio:
            numerator, denominator = (int(part) for part in ratio.groups())
            if denominator == 0:
                raise ValueError(f"invalid frame rate {value!r}: zero denominator")
            try:
                result = numerator / denominator
            except OverflowError:
                result = math.inf
        elif _DECIMAL.fullmatch(text):
            result = float(text)
        else:
            raise ValueError(f"invalid frame rate {value!r}; use 30, 29.97 or 30000/1001")
    else:
        result = _real(value, "frame rate")
    if not math.isfinite(result) or result <= 0:
        raise ValueError(f"frame rate must be finite and positive; got {value!r}")
    return result


def parse_bbox(value) -> tuple[float, float, float, float, float, float]:
    """An inclusive box from ``"xmin,ymin,zmin,xmax,ymax,zmax"`` or six numbers."""
    if isinstance(value, str):
        tokens = value.split(",")
        if len(tokens) != 6 or any(not token.strip() for token in tokens):
            raise ValueError(
                f"crop box must be six comma-separated numbers xmin,ymin,zmin,xmax,ymax,zmax; got {value!r}"
            )
        try:
            numbers = [float(token) for token in tokens]
        except ValueError as error:
            raise ValueError(f"crop box has a value that is not a number: {value!r}") from error
    elif isinstance(value, np.ndarray):
        if value.ndim != 1 or value.dtype == bool or not (
            np.issubdtype(value.dtype, np.integer) or np.issubdtype(value.dtype, np.floating)
        ):
            raise TypeError("a crop box array must be one-dimensional and numeric")
        numbers = [float(item) for item in value]
    elif isinstance(value, _ItemSequence) and not isinstance(value, (bytes, bytearray)):
        numbers = [_real(item, "crop box value") for item in value]
    else:
        raise TypeError("crop box must be a string or a sequence of six numbers")
    if len(numbers) != 6:
        raise ValueError(f"crop box needs six values; got {len(numbers)}")
    if not all(math.isfinite(number) for number in numbers):
        raise ValueError("crop box values must be finite")
    if any(numbers[axis] > numbers[axis + 3] for axis in range(3)):
        raise ValueError(f"crop box minimum exceeds its maximum: {tuple(numbers)}")
    return tuple(numbers)  # type: ignore[return-value]


def _require_open(sequence) -> None:
    if not isinstance(sequence, Sequence):
        raise TypeError(
            f"expected an open4d.Sequence; got {type(sequence).__name__}"
        )
    sequence._ensure_open()


class _Derived(Sequence):
    """A sequence computed from a parent, which must stay open (as a view's)."""

    def __init__(self, parent: Sequence, provider) -> None:
        self.parent = parent
        super().__init__(provider)

    @property
    def closed(self) -> bool:
        return self._closed or self.parent.closed

    def _ensure_open(self) -> None:
        super()._ensure_open()
        self.parent._ensure_open()


class _TrimProvider:
    def __init__(self, parent: Sequence, indices: range) -> None:
        self.parent = parent
        self.indices = indices
        self.metadata = parent.metadata
        # Frames cut from a changing sequence may still share connectivity.
        self.topology = (
            TopologyMode.UNKNOWN
            if parent.topology is TopologyMode.CHANGING and len(indices) < len(parent)
            else parent.topology
        )
        self.has_constant_vertex_count = parent.has_constant_vertex_count
        self.has_vertex_correspondence = parent.has_vertex_correspondence
        # Selection checked the values are nondecreasing; a parent view always
        # reports True, which must not leak into a saved artifact.
        self.allow_nonmonotonic_timestamps = False
        # Key-frame ordinals belong to the parent, so only INDEPENDENT survives
        # a cut; SEQUENTIAL is pessimistic but never wrong (as for views).
        self.dependency = (
            Dependency()
            if parent.dependency.mode is DependencyMode.INDEPENDENT
            else Dependency(mode=DependencyMode.SEQUENTIAL)
        )

    @property
    def frame_count(self) -> int:
        return len(self.indices)

    @property
    def timestamps(self) -> tuple[float, ...]:
        timestamps = self.parent.timestamps
        return tuple(timestamps[index] for index in self.indices)

    def get_frame(self, index: int) -> Frame:
        return self.parent[self.indices[index]]


class _RebaseProvider:
    def __init__(self, parent: Sequence) -> None:
        self.parent = parent
        self.metadata = parent.metadata
        self.topology = parent.topology
        self.dependency = parent.dependency
        self.has_constant_vertex_count = parent.has_constant_vertex_count
        self.has_vertex_correspondence = parent.has_vertex_correspondence
        self.allow_nonmonotonic_timestamps = parent.allow_nonmonotonic_timestamps

    @property
    def frame_count(self) -> int:
        return len(self.parent)

    @property
    def timestamps(self) -> tuple[float, ...]:
        timestamps = self.parent.timestamps
        return tuple(value - timestamps[0] for value in timestamps) if timestamps else ()

    def get_frame(self, index: int) -> Frame:
        frame = self.parent[index]
        return Frame(
            frame_index=index,
            timestamp=self.parent.timestamps[index] - self.parent.timestamps[0],
            geometry=frame.geometry,
            metadata=frame.metadata,
        )


def _rebase(sequence: Sequence) -> Sequence:
    """Renumber frames from 0 and start time at 0, keeping their spacing."""
    _require_open(sequence)
    return _Derived(sequence, _RebaseProvider(sequence))


def trim(
    sequence: Sequence,
    start: str | Real | None = None,
    end: str | Real | None = None,
    duration: str | Real | None = None,
    *,
    rebase: bool = False,
) -> Sequence:
    """Keep the frames whose time ``t`` satisfies ``start <= t < end``.

    ``t`` is measured from the first frame's timestamp, like ffmpeg's input
    seeking and V-DMC's ``k / fps``, so trimming an already trimmed sequence
    measures from its own first frame. Times are seconds or ffmpeg strings
    (``"00:05"``, ``"1.5"``, ``"500ms"``). ``end`` defaults to the end of the
    sequence; ``duration`` sets ``end = start + duration`` and wins over
    ``end``, with a warning, as in ffmpeg. An ``end`` past the last frame keeps
    the rest; a ``start`` past it, or a window with no frame, raises
    ``ValueError``.

    The result is lazy and keeps each frame's ``frame_index`` and
    ``timestamp``; ``rebase=True`` renumbers from 0 and starts time at 0.
    Timestamps must be nondecreasing (a reversed view is rejected). A provider
    without stored timestamps decodes every frame once to read them.
    """
    _require_open(sequence)
    if not isinstance(rebase, bool):
        raise TypeError("rebase must be bool")
    first = 0.0 if start is None else parse_time(start)
    last = None if end is None else parse_time(end)
    if duration is not None:
        length = parse_time(duration)
        if length <= 0:
            raise ValueError("duration must be positive")
        if last is not None:
            warnings.warn("both end and duration were given; duration wins", stacklevel=2)
        last = first + length
        if not math.isfinite(last):
            raise ValueError("start + duration is too large")
    elif last is not None and last <= first:
        raise ValueError(f"end ({last:g} s) must be after start ({first:g} s)")
    if not len(sequence):
        raise ValueError("cannot trim an empty sequence")
    timestamps = sequence.timestamps
    if any(a > b for a, b in zip(timestamps, timestamps[1:])):
        raise ValueError("trim needs nondecreasing timestamps; this sequence is not in time order")
    relative = [value - timestamps[0] for value in timestamps]
    scale = max(1.0, abs(timestamps[0]), abs(timestamps[-1]))

    def slack(bound: float) -> float:
        return _ULPS * math.ulp(max(scale, bound))

    lo = bisect.bisect_left(relative, first - slack(first))
    if lo == len(relative):
        raise ValueError(
            f"start {first:g} s is past the last frame at {relative[-1]:g} s"
        )
    if last is None:
        hi = len(relative)
    else:
        # A positive window never drops the frame at its start.
        hi = bisect.bisect_left(relative, last - min(slack(last), (last - first) / 2))
    if hi <= lo:
        raise ValueError(f"no frame lies in [{first:g} s, {last:g} s)")
    result: Sequence = _Derived(sequence, _TrimProvider(sequence, range(lo, hi)))
    return _rebase(result) if rebase else result


def _inside(positions: np.ndarray, box) -> np.ndarray:
    lower = np.asarray(box[:3], dtype=np.float64)
    upper = np.asarray(box[3:], dtype=np.float64)
    return np.all((positions >= lower) & (positions <= upper), axis=1)


def _face_mask(mesh: TriangleMesh, box) -> np.ndarray:
    inside = _inside(mesh.positions, box)
    triangles = mesh.triangles
    return inside[triangles[:, 0]] & inside[triangles[:, 1]] & inside[triangles[:, 2]]


@dataclass(frozen=True)
class _MeshSelection:
    """Kept faces, the original vertex of each output vertex, and new triangles."""

    faces: np.ndarray
    vertices: np.ndarray
    triangles: np.ndarray


def _select_faces(triangles: np.ndarray, vertex_count: int, faces: np.ndarray) -> _MeshSelection:
    kept = triangles[faces]
    used = np.zeros(vertex_count, dtype=bool)
    used[kept.reshape(-1)] = True
    # Original vertex order is kept, so a shared selection stays in
    # correspondence across frames.
    lookup = np.cumsum(used, dtype=np.int64) - 1
    return _MeshSelection(faces, np.flatnonzero(used), lookup[kept].astype(np.uint32))


def _gather(value: np.ndarray | None, rows: np.ndarray) -> np.ndarray | None:
    return None if value is None else value[rows]


def _apply_mesh(mesh: TriangleMesh, selection: _MeshSelection) -> TriangleMesh:
    faces, vertices = selection.faces, selection.vertices
    coordinates = mesh.texture_coordinates
    if coordinates is not None:
        coordinates = coordinates[faces] if coordinates.ndim == 3 else coordinates[vertices]
    attributes = {}
    for name, value in mesh.attributes.items():
        domain = mesh.attribute_domains[name]
        if domain == "vertex":
            attributes[name] = value[vertices]
        elif domain == "face":
            attributes[name] = value[faces]
        else:
            corners = value.reshape(len(faces), 3, *value.shape[1:])
            attributes[name] = corners[faces].reshape(3 * len(selection.triangles), *value.shape[1:])
    texture = mesh.texture
    if texture is not None and texture.material_ids is not None:
        texture = replace(texture, material_ids=texture.material_ids[faces])
    return TriangleMesh(
        positions=mesh.positions[vertices],
        # A copy, so frames sharing one cached selection do not share a buffer.
        triangles=selection.triangles.copy(),
        colors=_gather(mesh.colors, vertices),
        normals=_gather(mesh.normals, vertices),
        texture_coordinates=coordinates,
        attributes=attributes,
        attribute_domains=dict(mesh.attribute_domains),
        texture=texture,
    )


def _crop_points(geometry, box, frame: Frame):
    keep = _inside(geometry.positions, box)
    if not keep.any():
        raise ValueError(f"no point of frame {frame.frame_index} is inside the crop box")
    attributes = {name: value[keep] for name, value in geometry.attributes.items()}
    if isinstance(geometry, GaussianCloud):
        return GaussianCloud(
            positions=geometry.positions[keep],
            scales=geometry.scales[keep],
            rotations=geometry.rotations[keep],
            opacities=geometry.opacities[keep],
            colors=_gather(geometry.colors, keep),
            attributes=attributes,
        )
    return PointCloud(
        positions=geometry.positions[keep],
        colors=_gather(geometry.colors, keep),
        normals=_gather(geometry.normals, keep),
        attributes=attributes,
    )


def _crop_geometry(frame: Frame, box, shared: _MeshSelection | None):
    geometry = frame.geometry
    if isinstance(geometry, TriangleMesh):
        if shared is not None:
            return _apply_mesh(geometry, shared)
        if not len(geometry.triangles):
            # A point-only PLY loads as a mesh without triangles: crop its
            # vertices; empty face-domain fields stay empty.
            keep = _inside(geometry.positions, box)
            if not keep.any():
                raise ValueError(f"no vertex of frame {frame.frame_index} is inside the crop box")
            vertices = np.flatnonzero(keep)
            empty = np.zeros(0, dtype=bool)
            return _apply_mesh(
                geometry, _MeshSelection(empty, vertices, geometry.triangles)
            )
        faces = _face_mask(geometry, box)
        if not faces.any():
            raise ValueError(f"no triangle of frame {frame.frame_index} is inside the crop box")
        return _apply_mesh(geometry, _select_faces(geometry.triangles, len(geometry.positions), faces))
    if isinstance(geometry, (PointCloud, GaussianCloud)):
        return _crop_points(geometry, box, frame)
    raise TypeError(
        "crop supports triangle meshes, point clouds and Gaussian clouds; "
        f"frame {frame.frame_index} holds {geometry.representation.value}"
    )


class _CropProvider:
    def __init__(self, parent: Sequence, box, shared: _MeshSelection | None) -> None:
        self.parent = parent
        self.box = box
        self.shared = shared
        self.metadata = parent.metadata
        self.dependency = parent.dependency
        self.allow_nonmonotonic_timestamps = parent.allow_nonmonotonic_timestamps
        if shared is not None:
            self.topology = TopologyMode.FIXED
            self.has_constant_vertex_count = True
            self.has_vertex_correspondence = parent.has_vertex_correspondence
        else:
            self.topology = TopologyMode.UNKNOWN
            self.has_constant_vertex_count = None
            self.has_vertex_correspondence = None

    @property
    def frame_count(self) -> int:
        return len(self.parent)

    @property
    def timestamps(self) -> tuple[float, ...]:
        return self.parent.timestamps

    def get_frame(self, index: int) -> Frame:
        frame = self.parent[index]
        return Frame(
            frame_index=frame.frame_index,
            timestamp=frame.timestamp,
            geometry=_crop_geometry(frame, self.box, self.shared),
            metadata=frame.metadata,
        )


def _shared_selection(sequence: Sequence, box) -> _MeshSelection | None:
    """V-DMC's shared face set: triangles inside the box on every frame.

    Applies only when every frame has the same ordered triangles; stops at the
    first frame that shows otherwise. A CHANGING declaration is not trusted
    here, since a trimmed clip of a changing sequence can be tracked.
    """
    if len(sequence) < 2 or sequence.has_vertex_correspondence is False:
        return None
    first = sequence[0]
    if not isinstance(first.geometry, TriangleMesh) or not len(first.geometry.triangles):
        return None
    triangles = first.geometry.triangles
    shared = None
    counts: list[tuple[int, int]] = []
    for ordinal in range(len(sequence)):
        frame = first if ordinal == 0 else sequence[ordinal]
        mesh = frame.geometry
        if not isinstance(mesh, TriangleMesh) or (
            mesh.triangles is not triangles and not np.array_equal(mesh.triangles, triangles)
        ):
            return None
        faces = _face_mask(mesh, box)
        count = int(faces.sum())
        if not count:
            raise ValueError(f"no triangle of frame {frame.frame_index} is inside the crop box")
        counts.append((count, frame.frame_index))
        shared = faces if shared is None else shared & faces
    kept = int(shared.sum())
    if not kept:
        warnings.warn(
            "no triangle is inside the crop box on every frame; cropping each frame "
            "on its own, so the output is no longer tracked",
            stacklevel=3,
        )
        return None
    dropped = max(count for count, _ in counts) - kept
    if dropped:
        # The first frame with the largest loss, as V-DMC reports it.
        frame_index = next(index for count, index in counts if count - kept == dropped)
        warnings.warn(
            f"the shared face set drops up to {dropped} triangles that are inside the box "
            f"on frame {frame_index}; per_frame=True keeps them but untracks the output",
            stacklevel=3,
        )
    return _select_faces(triangles, len(first.geometry.positions), shared)


def crop(sequence: Sequence, bbox, *, per_frame: bool = False) -> Sequence:
    """Keep the geometry inside an inclusive axis-aligned box.

    ``bbox`` is ``(xmin, ymin, zmin, xmax, ymax, zmax)`` or the same as a
    comma-separated string. Triangles are kept whole when all three vertices
    are inside (no clipping) and vertices are compacted in their original
    order; points and Gaussian centres are kept when inside. Every per-vertex,
    per-face and per-corner field follows, texture images are kept as they
    are, and a frame left empty raises ``ValueError`` when it is read.

    When every frame has the same triangles (a tracked mesh), the triangles
    inside on *every* frame are kept on all frames, so the output stays
    tracked; a warning gives the largest number of triangles this drops.
    Finding that set reads each frame once here, before output, so encoding
    reads frames twice. ``per_frame=True`` crops each frame on its own in one
    lazy pass, and the output is no longer tracked.
    """
    _require_open(sequence)
    if not isinstance(per_frame, bool):
        raise TypeError("per_frame must be bool")
    box = parse_bbox(bbox)
    if not len(sequence):
        raise ValueError("cannot crop an empty sequence")
    shared = None if per_frame else _shared_selection(sequence, box)
    return _Derived(sequence, _CropProvider(sequence, box, shared))


def _elements(geometry) -> tuple[str, int]:
    if isinstance(geometry, TriangleMesh) and len(geometry.triangles):
        return "triangles", len(geometry.triangles)
    if isinstance(geometry, (TriangleMesh, PointCloud)):
        return "points", len(geometry.positions)
    if isinstance(geometry, GaussianCloud):
        return "gaussians", len(geometry.positions)
    raise TypeError(
        "probe supports triangle meshes, point clouds and Gaussian clouds; "
        f"got {geometry.representation.value}"
    )


def _inside_count(geometry, box) -> int:
    if isinstance(geometry, TriangleMesh) and len(geometry.triangles):
        return int(_face_mask(geometry, box).sum())
    return int(_inside(geometry.positions, box).sum())


def probe(
    sequence: Sequence,
    *,
    start=None,
    end=None,
    duration=None,
    bbox=None,
    per_frame: bool = False,
) -> dict:
    """Report what `trim` and `crop` would keep, without raising on empty frames."""
    _require_open(sequence)
    if not len(sequence):
        raise ValueError("cannot probe an empty sequence")
    box = None if bbox is None else parse_bbox(bbox)
    timestamps = sequence.timestamps
    selected = (
        trim(sequence, start, end, duration)
        if any(value is not None for value in (start, end, duration))
        else sequence
    )
    kept_times = selected.timestamps
    frames = []
    lower = upper = None
    triangles = None
    shared = None
    tracked = (box is not None and not per_frame and len(selected) > 1
               and sequence.has_vertex_correspondence is not False)
    for frame in selected:
        geometry = frame.geometry
        kind, count = _elements(geometry)
        record = {"frame_index": frame.frame_index, "elements": kind, "count": count}
        positions = geometry.positions
        if len(positions):
            low, high = positions.min(axis=0), positions.max(axis=0)
            lower = low if lower is None else np.minimum(lower, low)
            upper = high if upper is None else np.maximum(upper, high)
        if box is not None:
            record["inside"] = _inside_count(geometry, box)
            if tracked:
                if kind != "triangles" or (triangles is not None and not np.array_equal(
                        geometry.triangles, triangles)):
                    tracked = False
                else:
                    triangles = geometry.triangles if triangles is None else triangles
                    faces = _face_mask(geometry, box)
                    shared = faces if shared is None else shared & faces
        frames.append(record)
    counts = [record["count"] for record in frames]
    report = {
        "source": {
            "frame_count": len(sequence),
            "first_timestamp": timestamps[0],
            "last_timestamp": timestamps[-1],
        },
        "kept": {
            "frame_count": len(selected),
            "first_frame_index": frames[0]["frame_index"],
            "last_frame_index": frames[-1]["frame_index"],
            "start": kept_times[0] - timestamps[0],
            "end": kept_times[-1] - timestamps[0],
        },
        "elements": {"min": min(counts), "max": max(counts)},
        "bounds": None if lower is None else [*map(float, lower), *map(float, upper)],
        "frames": frames,
    }
    if box is not None:
        report["crop"] = {
            "bbox": list(box),
            "shared": int(shared.sum()) if tracked and shared is not None else None,
            "empty_frames": [record["frame_index"] for record in frames if not record["inside"]],
        }
    return report
