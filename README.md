<p align="center">
  <img src="docs/_static/Open4D_logo.png" alt="Open4D logo" width="480">
</p>

# Open4D: An Open Platform for 4D Spatial Data

<h4>
    <a href="https://open4dfoundation.github.io/">Homepage</a> |
    <a href="#installation">Installation</a> |
    <a href="#installation">Quick Start</a> |
</h4>

Open4D is an open, research-driven platform for the representation, compression, processing, streaming, 
and rendering of 4D spatial data. It supports diverse 3D/4D representations, including point clouds,
meshes, neural radiance fields (NeRFs), and Gaussian Splatting, and is designed to empower applications in XR, 
robotics, teleoperation, digital twins, and autonomous systems.

**Core features of Open4D:**

- 4D Codecs (Mesh, Point Cloud, Gaussian Splatting)
- 4D spatial data visualization
- 4D Scene Reconstruction
- Mobile volumetric video streaming
- Unity VR playback system

## News

## Installation

### Install from source

Open4D supports Python 3.10–3.13.

```bash
# Clone Open4D
git clone https://github.com/open4dfoundation/Open4D.git
cd Open4D
conda create -n open4d python=3.12 pip
conda activate open4d
python -m pip install .
```

```bash
# Installing features
python -m pip install '.[player]'    # Interactive mesh viewer and GIF export
python -m pip install '.[usd]'       # Read and write OpenUSD sequences
python -m pip install '.[metrics]'   # Compare geometry across sequences
python -m pip install '.[open3d]'    # RGB-D reconstruction (Python 3.10–3.13, Open3D 0.19.x)
python -m pip install '.[gaussians]' # Read Gaussian splats from PLY files
```

## Quick Start

With the `player` extra installed, run these commands in your terminal to generate and play a mesh wave:

```bash
open4d demo open4d-demo --frames 30
open4d view open4d-demo
```

The first command creates the `open4d-demo` folder. Run it once. To replay
the sequence, run the second command. In the viewer, drag to rotate,
press **Space** to pause or resume, and press **Q** to close the window.

To generate and view the same wave in a Python:

```python
import open4d
from open4d.demo import mesh_sequence

sequence = mesh_sequence(frames=30)
open4d.visualize(sequence)
```

If you want to play other mesh sequences, replace the `mesh_sequence(...)` call with:

```python
sequence = open4d.load("my_frames", fps=30)
```


## 4D Codec

`open4d.encode` uses V-DMC by default for mesh sequences. From the Open4D
checkout, install the adapter:

```bash
python -m pip install ./open4d/codecs/_adapters/vdmc
```

### Codec installation

Build the native V-DMC encoder and decoder.

```bash
open4d backend install vdmc --accept-license
```


### Encode and decode

Run this example in Python to compress a 30-frame mesh wave into `wave.o4d`
and decode it:

```python
import open4d
from open4d.demo import mesh_sequence

sequence = mesh_sequence(frames=30)
open4d.encode(sequence, "wave.o4d", codec="vdmc")

with open4d.decode("wave.o4d") as decoded:
    print(len(decoded), "frames")  # 30 frames
```

To encode your own sequence (`.obj` or `.ply`), pass its folder path as the first
argument to `open4d.encode`. To play the decoded sequence:

```bash
open4d view wave.o4d
```


## Data and live visualization

Examples are created in a cache on first use, outside the package download:

```python
sample = open4d.data.SyntheticMeshSequence()
with open4d.load(sample.path) as sequence:
    open4d.visualize(sequence)
```

`SyntheticGaussianSequence().load()` provides GaussianCloud frames. Both
examples are synthetic and MIT licensed. External datasets and model weights
use separate `DatasetSpec` records with an HTTPS URL, SHA-256 and their own
license; cached files are reverified on access. No restricted basketball capture
or unverified neural checkpoint is hosted or bundled.

For a live TCP receiver, the stateful viewer keeps its event loop responsive:

```python
with open4d.receive(port=47004) as receiver:
    with open4d.Visualizer(title="Live capture") as viewer:
        viewer.stream(receiver)
```

The viewer supports meshes, points, explicit UV textures, Gaussian splats and a
baseline pane. Gaussians are drawn from their covariance with depth-sorted alpha
blending and view-dependent SH color; `visualize` also takes a list of
`GaussianSplats` or a `GaussianRun`.

The [notebook](https://github.com/open4dfoundation/open4dfoundation.github.io/blob/main/wiki-src/examples/open4d_sequence_codec.ipynb) walks through these calls,
reconstruction and streaming in separate short cells.
Short `.o4d` examples:

- [Preserve compressed state through USDC](https://github.com/open4dfoundation/open4dfoundation.github.io/blob/main/wiki-src/examples/o4d/01_container_and_usdc.ipynb)
- [The eight mesh codecs](https://github.com/open4dfoundation/open4dfoundation.github.io/blob/main/wiki-src/examples/o4d/02_mesh_codecs.ipynb)
- [Vega, QUEEN and 3DGStream](https://github.com/open4dfoundation/open4dfoundation.github.io/blob/main/wiki-src/examples/o4d/03_gaussian_codecs.ipynb)
- [ReRF](https://github.com/open4dfoundation/open4dfoundation.github.io/blob/main/wiki-src/examples/o4d/04_rerf.ipynb)

| Codec | Input | Output | Backend setup |
| --- | --- | --- | --- |
| `vdmc` | Mesh sequence | `.o4d` | Build the V-DMC submodule and configure its encoder and decoder |
| `faster_vdmc` | Mesh sequence | `.o4d` | Build the faster V-DMC submodule and configure its encoder and decoder |
| `tvmc` | Mesh sequence | `.o4d` | [TVMC setup](https://github.com/open4dfoundation/Open4D/blob/main/open4d/codecs/tvmc/source/README.md) |
| `tsmc` | Mesh sequence | `.o4d` | [TSMC setup](https://github.com/open4dfoundation/Open4D/blob/main/open4d/codecs/tsmc/source/README.md) |
| `klt` | Mesh sequence converted to TSDF volumes | `.o4d` | Research source and `.[klt]` |
| `n4mc` | Mesh sequence converted to TSDF volumes | `.o4d` | Research source and `.[n4mc]` |
| `qndf`, `qndf-int8` | Mesh frames | `.o4d` | Research source and `.[qndf]` |
| `vega` | Gaussian splat frames or native run | `.o4d` | [Vega CUDA environment](https://github.com/open4dfoundation/Open4D/blob/main/open4d/codecs/vega/source/README.md) |
| `queen`, `3dgstream`, `rerf` | Native temporal research output | `.o4d`, with native USDC interchange | Method-specific CUDA runtime for evaluation |

All twelve public codecs write standalone `.o4d` files whose profile identifies
the codec. Existing native outputs can be packed without recompression. Standard
PLY, OBJ and USD import/export remain available.

Mesh codecs decode to mesh sequences for ordinary USDC geometry export.
To preserve a compressed artifact exactly, construct `open4d.NativeSequence`
and save it to USDC using the custom `O4D` prim, as shown in the
[container notebook](https://github.com/open4dfoundation/open4dfoundation.github.io/blob/main/wiki-src/examples/o4d/01_container_and_usdc.ipynb). This works with
every O4D profile. Gaussian and field methods load as `NativeSequence` and
evaluate their native models explicitly. N4MC shares a model across independent
frame latents; QNDF has independent frame models.
[O4D](https://open4dfoundation.github.io/wiki/api/#o4d-format) is a custom container for native codec payloads,
including V-DMC encoder bitstreams; the container itself is not MPEG V-DMC
interchange. Convert older artifacts with `open4d.migrate_legacy`.

KLT, N4MC and QNDF run in Python. TVMC, TSMC, V-DMC and Gaussian methods use
separate research runtimes. N4MC shares a model across independently coded frame
latents; QNDF fits an independent displacement model per frame. Research geometry
profiles reject attributes they cannot preserve. V-DMC and Faster V-DMC also
offer native lossy UV/texture coding with `attributes="texture"` and an explicit
`texture_encoder_config=`. This requires one uint8 sRGB map per frame. Draco's
native named attributes preserve vertex, face and corner data; its texture
pixels use an explicitly identified lossless auxiliary payload.

N4MC's automatic device selection uses CPU when the installed Apple Metal/MPS
runtime lacks `ConvTranspose3D`. An explicit unsupported `device="mps"` request
raises a diagnostic before training; use `device="cpu"` or `device="auto"`.

`open4d.available_codecs()` lists adapters, including those whose optional
backend is not installed. Draco and generic array compressors remain in the
research/benchmark code, outside the public codec choices.

For an installed wheel, point KLT, N4MC and QNDF at a source checkout:

```bash
export OPEN4D_RESEARCH_ROOT=/path/to/Open4D
```

V-DMC is not part of the package; build it separately and point Open4D at it.
The source tree is enough when it was built with upstream `build.sh` or
`scripts/build_vdmc_macos.sh`, which put the programs in `build/Release/bin`:

```bash
export OPEN4D_VDMC_ROOT=/path/to/mpeg-vdmc-tm
```

`OPEN4D_VDMC_ENCODER` and `OPEN4D_VDMC_DECODER` select the programs directly.
Use `OPEN4D_FASTER_VDMC_ROOT` (or `_ENCODER` and `_DECODER`) for the faster
fork. Encoder and decoder configurations can be supplied with
`encoder_config=` and `decoder_config=`. TVMC and TSMC accept `backend=` for
the method's source directory and `python=` for its environment. Codec options
are ordinary keyword arguments to `encode` or `decode`.

Draco has Linux and macOS build recipes. V-DMC and Faster V-DMC have Linux
x86-64 recipes, with every source dependency pinned to a full commit. Builds
run outside the checkout, register only after a native encode/decode smoke
test, and retain output hashes for `doctor`. Other backends currently support
`backend attach NAME SOURCE --python /path/to/python`; their automatic
acquisition/build workflows remain incomplete. Runtime license decisions and
redistribution rights remain separate from successful installation.

## Reconstruct from depth images

```python
import numpy as np
import open4d

# A small synthetic camera looking at a flat surface one metre away.
depth = np.full((3, 48, 64), 1000, dtype=np.uint16)
sequence = open4d.reconstruct(depth, intrinsics=(60, 60, 31.5, 23.5))
open4d.visualize(sequence)
```

For real captures, `depth` has shape `(frames, height, width)` and is in
millimetres by default. Zero means missing depth. Pass `color=rgb` for aligned
RGB images with shape `(frames, height, width, 3)` and dtype `uint8`.
`intrinsics=(fx, fy, cx, cy)` must come from your camera calibration; the values
above belong only to the synthetic example. Use `depth_scale=1` for metres.

Moving cameras need `camera_poses=`: camera-to-world 4 by 4 matrices with
translation in metres. Several cameras can contribute to each frame. Each
timestamp is reconstructed separately so motion is preserved.

Saved two-camera captures load with `capture = open4d.load_rgbd_capture(pairs,
calibration)`, then `open4d.reconstruct(capture, refine_poses=True, device="cuda")`;
see [the RGB-D capture guide](https://open4dfoundation.github.io/wiki/guides/rgbd/).

## Stream mesh, point and Gaussian frames

Run the receiver first in one Python process:

```python
from open4d import receive

with receive() as frames:
    for frame in frames:
        print(frame.frame_index, len(frame.geometry.positions), "vertices")
```

Then send from another:

```python
from open4d import send
from open4d.demo import mesh_sequence

send(mesh_sequence(frames=30))
```

`send(..., profile="zlib")` selects O4S2 compression for mesh, point and Gaussian
frames. `raw`, `zlib`, `zstd`, `quantized` and `draco` profiles have different
dependencies and attribute contracts; Draco accepts meshes and points. Without
a profile, `send` retains the original uncompressed mesh protocol. Both are
accepted by `receive`.

For capture-time encoding with bounded queues:

```python
from open4d.transport import LiveSender

with LiveSender(profile="quantized", latest=True, send_deadline=.2) as sender:
    for frame in capture_frames:
        sender.submit(frame)
print(sender.stats.encode.mean, sender.stats.sent, sender.stats.dropped)
```

`latest=False` applies backpressure and delivers every frame. `latest=True`
replaces stale capture frames and repairs dependent packet chains with a new
keyframe after a drop. Texture images are rejected by these live profiles.
`python -m scripts.validate_live --help` provides separate sender/receiver
processes, exact hashes for lossless arrays, stage timings and Qt playback.

To keep what arrives, record it and save it like any other sequence:

```python
import open4d

with open4d.receive() as receiver:
    recording = receiver.record(duration=10)  # or max_frames=, or until the sender ends
    print(receiver.stats.fps, receiver.stats.bits_per_second)
open4d.save(recording, "capture.usdc")
```

`receiver.close()` from another thread stops a receiver that is waiting.

Frames are sent at their recorded frame timing. Without a profile, `send`
transmits [uncompressed decoded mesh arrays](open4d/transport/_tcp.py#L181-L182);
the O4S2 [`zlib` and `zstd`](open4d/codecs/_stream_profiles.py#L179-L182),
[`lossless`](open4d/codecs/_stream_profiles.py#L494-L497),
[`quantized`](open4d/codecs/_stream_profiles.py#L280) and
[`draco`](open4d/codecs/_stream_profiles.py#L418) profiles compress, while `raw`
does not. Both calls default to this computer on port 47004.
Pass `host=` and `port=` for another address. Remote transport needs a trusted
network or SSH tunnel; this protocol has no authentication or encryption.
Use `realtime=False` to transfer a recorded sequence as fast as possible.

The camera capture and native reconstruction programs are described in
[the RGB-D capture guide](https://open4dfoundation.github.io/wiki/guides/rgbd/).

## Compare methods in a user study

[open4d/streamer/study](https://github.com/open4dfoundation/Open4D/blob/main/open4d/streamer/study/README.md) is a browser app that runs one
participant through several streaming methods — Ours, ViVo, NAVA and Vega —
under the same network trace, from the same start view, along the same camera
path, and asks them to rate each clip. The trace can be uploaded in the browser;
the results export as CSV.

```bash
cd open4d/streamer/study/system/WebClient && npm install && node build.js
cd ../.. && PYTHONPATH=/path/to/4DVideoStreaming PYTHON_BIN=<env-python> scripts/run_web_demo.sh
# then open http://<host>:3000/web/
```

It needs a checkout of the 4DVideoStreaming research repo for the ladder solver
and the baseline servers.

## Gaussian splats

Read splat frames, then encode them with the local Vega adaptation:

```python
from open4d import load_gaussians, encode, decode

frames = [load_gaussians("frame_0000.ply"), load_gaussians("frame_0001.ply")]
encoded = encode(frames, "capture.o4d", codec="vega")
native = decode(encoded)  # no CUDA needed to inspect native state
decoded = native.decode()  # requires the Vega runtime
```

A `GaussianSplats` frame contains `positions` `(N, 3)`, positive `scales`
`(N, 3)`, normalized `rotations` `(N, 4)` in wxyz order, `opacities` `(N,)`
between 0 and 1, and `spherical_harmonics` `(N, K, 3)`. The PLY reader converts
stored log scales and opacity logits to these values.

Vega uses a learned color model. Its decoded `NeuralGaussianFrame` retains
that model in `appearance`; call `frame.appearance.colors(directions)` to get
RGB values for camera-to-splat directions. The current adapter supports one
native group per run and rejects output requiring several color models.
It does not replace the learned colors with invented SH coefficients.

QUEEN and 3DGStream reconstruct splats from calibrated camera images. After
[setting up their runtime](https://github.com/open4dfoundation/Open4D/blob/main/open4d/reconstruction/gs_tools/README.md):

```python
run = open4d.reconstruct("my_scene", "queen_output", method="queen")
video = run.render()
```

`method="3dgstream"` selects 3DGStream. Each method requires its own input
layout and CUDA environment. `runtime=` selects the `gs_tools` directory and
`python=` its Python interpreter. Vega uses its own source directory through
`runtime=` or `OPEN4D_VEGA_ROOT`. `run.load_frame(0)` reads a saved dense PLY;
it does not decode a compressed temporal residual. A 3DGStream frame includes the
Gaussians its second stage added. 3DGStream rendering still requires its native
CUDA runtime. Decoded splats also render in the Qt viewer and travel through
the O4S2 TCP profiles with their SH coefficients.

Without `config=`, QUEEN uses upstream's `dynerf.yaml`, saved as
`queen_config.yaml`, with MiDaS depth priors disabled. Enable them with
`depth_priors=True` and the separate interpreter shown below.
3DGStream defaults to the paper's per-frame schedule in
`gs_tools/configs/3dgstream/paper.json`; arguments that Open4D passes, and
`options=`, take precedence over a config file.

### ORBIT captures

Both methods accept an ORBIT object folder or a scene read with `load_orbit`.
Converted inputs are saved in `output/input`:

```python
scene = open4d.load_orbit("ORBIT_datasets_gaussian", "basketball")
print(len(scene), [camera.view_id for camera in scene.cameras])
run = open4d.reconstruct(scene, "basketball_queen", method="queen", frames=10)
```

`frames=` takes a count or a contiguous range, `max_width=` downscales wider
images (1600 pixels by default), and `test_views=` lists the cameras held out
for evaluation (the first by default; `()` trains on every camera). Initial points
fill the object's bounds. On a black background, `initial_points="carve"` uses
the first frame's visual hull instead: the object itself comes out more
accurate, but the hull's excess volume adds background haze and Gaussians.
Cameras must be fixed, undistorted,
with square pixels and a centred principal point. Reading images needs the
`gaussians` extra.

MiDaS requires `timm==0.6.13`. Pass an interpreter with its requirements installed
to compute and cache depth priors:

```python
run = open4d.reconstruct(scene, "basketball_queen", method="queen",
                         depth_priors=True, depth_python="/path/to/midas-env/bin/python")
```

QUEEN's depth initialisation also fills uncovered black backgrounds with points;
`reconstruct` warns for black-background ORBIT captures.

## Other tools

- `open4d demo`, `open4d inspect` and `open4d view` provide command-line access.
  `open4d inspect capture.o4d` reads the codec, timing and payload sizes of
  any `.o4d` without its codec backend; `--decode` also reports geometry.
- `open4d.io.write_sequence` exports mesh folders; `open4d.save` writes OpenUSD
  or `.o4d` with an explicitly selected codec.
- `open4d.compare_sequences("input_frames/", "capture.o4d")` measures mesh
  error between sequences or paths with the `.[metrics]` extra; see
  [comparing sequences](https://open4dfoundation.github.io/wiki/api/#comparing-sequences).
- [Viewer examples](https://open4dfoundation.github.io/wiki/guides/visualization/) include GIF export and comparisons.
- [Contributor setup and tests](https://github.com/open4dfoundation/Open4D/blob/main/.github/CONTRIBUTING.md) cover optional dependencies and packaging.

Publication is still blocked by the unresolved component rights
in [THIRD_PARTY.md](https://github.com/open4dfoundation/Open4D/blob/main/.github/THIRD_PARTY.md); preparing the package does not resolve them.
