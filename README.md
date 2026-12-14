<p align="center">
  <img src="docs/_static/Open4D_logo.png" alt="Open4D logo" width="480">
</p>

# Open4D: An Open Platform for 4D Spatial Data

<h4>
    <a href="https://open4dfoundation.github.io/">Homepage</a> |
    <a href="#installation">Installation</a> |
    <a href="#quick-start">Quick Start</a> |
    <a href="#4d-codec">4D Codec</a> |
    <a href="#volumetric-video-streaming">Streaming</a> |
    <a href="#4d-reconstruction">Reconstruction</a>
</h4>

Open4D is an open, research-driven platform for the representation, compression, processing, streaming, 
and rendering of 4D spatial data. It supports diverse 3D/4D representations, including point clouds,
meshes, neural radiance fields (NeRFs), and Gaussian Splatting, and is designed to empower applications in XR, 
robotics, teleoperation, digital twins, and autonomous systems.

**Core features of Open4D:**

- 4D Codecs (Mesh, Point Cloud, Gaussian Splatting)
- 4D spatial data visualization
- Mobile volumetric video streaming
- 4D Scene Reconstruction
- 4D data comparison tools
- Unity VR playback system

## News

- **August 2026** — Open4D v0.1.0 is released!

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

Run this example from the repository root to compress a 30-frame mesh wave into `./data/wave.o4d`
and decode it:

```python
import open4d
from open4d.demo import mesh_sequence

sequence = mesh_sequence(frames=30)
open4d.encode(sequence, "./data/wave.o4d", codec="vdmc")

with open4d.decode("./data/wave.o4d") as decoded:
    print(len(decoded), "frames") 
```

To encode your own sequence (`.obj` or `.ply`), pass its folder path as the first
argument to `open4d.encode`. To play the decoded sequence:

```bash
open4d view ./data/wave.o4d
```


### Trim and crop

`open4d.trim` cuts a sequence by time and `open4d.crop` keeps the geometry
inside a 3D box. Both run before any codec and return a lazy sequence:

```python
with open4d.load("capture", fps=30) as sequence:
    clip = open4d.trim(sequence, "00:05", "00:10")      # or start=5, duration=5
    clip = open4d.crop(clip, (-0.5, -0.5, 0, 0.5, 0.5, 2))
    open4d.encode(clip, "clip.o4d", codec="npz")
```

The same with the command line, using ffmpeg-style flags:

```bash
open4d trim -i capture -o clip -ss 00:05 -to 00:10
open4d crop -i capture -o clip.o4d --crop-bbox -0.5,-0.5,0,0.5,0.5,2 -t 5
open4d probe -i capture -ss 5 -t 5 --crop-bbox -0.5,-0.5,0,0.5,0.5,2
```

- Time is measured from the first frame. Frames with `start <= t < end` are
  kept. Times are seconds or `[HH:]MM:SS[.frac]`, with `ms` and `us` suffixes
  accepted on plain seconds. `-t` sets the duration and wins over `-to`.
- The box is inclusive. Mesh triangles are kept whole when all three vertices
  are inside, without clipping. Point positions and Gaussian centres are kept
  when inside. Vertex, face and corner fields follow the kept geometry.
  Texture images are not changed.
- For a tracked mesh, where every frame has the same triangles, crop keeps
  the triangles that are inside on every frame, so the output stays tracked.
  It warns when this drops triangles that are inside on some frames.
  `per_frame=True` (`--crop-per-frame`) crops each frame separately instead.
- The Python functions keep frame indices and timestamps. The commands write
  output numbered from frame 0 at time 0, unless `--keep-timestamps` is
  given. A `.o4d` output defaults to the lossless `npz` codec. Pass
  `--codec` and `--codec-option KEY=VALUE` to select and configure another
  codec.
- The result can be encoded by the core codecs (`npz`, `raw`, `deflate`,
  `bzip2`, `lzma`, `rle`) and by the mesh research codecs (V-DMC, Faster
  V-DMC, TVMC, TSMC, KLT, N4MC, QNDF), subject to each codec's own input
  limits. QUEEN, 3DGStream, ReRF and Vega encode native training runs, so
  they cannot take an edited sequence. Native runs and neural frames cannot
  be trimmed or cropped either.

## Volumetric Video Streaming

### Try an example
The `player` extra is required for streaming feature.

**Terminal 1: Receiver.** Leave it running while you start the sender.

```python
import open4d

with open4d.receive(port=47004) as receiver:
    with open4d.Visualizer(title="Live mesh wave") as viewer:
        print("Listening on 127.0.0.1:47004", flush=True)
        count = viewer.stream(receiver)
        print(f"Displayed {count} frames")
```

**Terminal 2: Sender.** When Terminal 1 prints `Listening`, run:

```python
from open4d import send
from open4d.demo import mesh_sequence

send(mesh_sequence(frames=30), host="127.0.0.1", port=47004)
```

The receiver displays the 30-frame wave and closes when the sender finishes.

### Stream mesh, point clouds, NeRFs, and Gaussian Splats

Open4D provides volumetric video streaming systems that enable streaming of mesh, point-cloud, NeRF, and Gaussian splat.
See the [streaming systems and dataset requirements](open4d/streamer/study/README.md).

### On-demand

Serve the `./data/wave.o4d` file created in **Encode and decode**. From the
repository root, install the browser streamer in your `open4d` environment:

```bash
python -m pip install -e ./open4d/streamer
```

Start the HTTP server from the same directory:

```python
import open4d

open4d.stream(
    "./data/wave.o4d",
    out_dir="./data/wave-stream",
    rungs=["ply"],
    port=8770,
    open_browser=False,
)
```

Open the printed URL in a browser to play or seek through the wave. Press Ctrl+C in
the server terminal to stop it.

### Live streaming

**Terminal 1: Receiver.**

```python
import open4d

with open4d.receive(port=47004) as receiver:
    with open4d.Visualizer(title="Live mesh wave") as viewer:
        print("Listening on 127.0.0.1:47004", flush=True)
        count = viewer.stream(receiver)
        print(f"Displayed {count} frames")
```

**Terminal 2: Sender.** When Terminal 1 prints `Listening`, run:

```python
import time
from open4d.demo import mesh_sequence
from open4d.transport import LiveSender

with LiveSender(profile="quantized", latest=True, send_deadline=0.2) as sender:
    for frame in mesh_sequence(frames=30):
        sender.submit(frame)
        time.sleep(1 / 30)

print(f"Sent {sender.stats.sent}, dropped {sender.stats.dropped}")
```

The delay simulates a camera producing about 30 frames per second. With
`latest=True`, newer frames can replace older ones when a queue fills.
`send_deadline=0.2` drops a frame if it has waited more than 200 ms since
submission when its turn to send arrives.

## 4D Reconstruction

```python
import numpy as np
import open4d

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


## Communication channels

- Report bugs and request features on [GitHub Issues](https://github.com/open4dfoundation/Open4D/issues).
- Ask questions and discuss how to use Open4D on [GitHub Discussions](https://github.com/open4dfoundation/Open4D/discussions).
