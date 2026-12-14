"""Open4D public Python API."""

from importlib.metadata import PackageNotFoundError, version as _version

try:
    __version__ = _version("open4d")
except PackageNotFoundError:  # running from a source tree without installation
    __version__ = "0+unknown"

from .core import (
    ATTRIBUTE_FLOAT_DTYPE,
    ATTRIBUTE_INT_DTYPE,
    COLOR_DTYPE,
    INDEX_DTYPE,
    NORMAL_DTYPE,
    POSITION_DTYPE,
    UV_DTYPE,
    Dependency,
    DependencyMode,
    Frame,
    FrameProvider,
    GaussianCloud,
    Geometry,
    MemoryFrameProvider,
    MeshTexture,
    PointCloud,
    Representation,
    Sequence,
    SequenceView,
    TextureImage,
    TopologyMode,
    TriangleMesh,
    dtypes,
)
from ._api import load, save, unload, reconstruct, stream
from ._streamer import StreamerDependencyError
from .codecs import available_codecs, decode_sequence as decode, encode_sequence as encode, migrate_legacy
from .transport import receive, send
from .gaussians import GaussianSplats, GaussianRun, NeuralGaussianFrame, load_gaussians
from .metrics import compare_meshes, compare_sequences
from .edit import crop, trim
from .visualization import Visualizer, visualize
from .native import NativeSequence, NeuralFieldFrame, import_native
from .orbit import OrbitCamera, OrbitScene, load_orbit
from .reconstruction.rgbd import RGBDCapture, load_capture as load_rgbd_capture
from .reconstruction import MultiviewCapture, available_methods
from . import data, ml

__all__ = [
    "ATTRIBUTE_FLOAT_DTYPE",
    "ATTRIBUTE_INT_DTYPE",
    "COLOR_DTYPE",
    "Dependency",
    "DependencyMode",
    "Frame",
    "GaussianSplats",
    "GaussianRun",
    "NeuralGaussianFrame",
    "NativeSequence",
    "NeuralFieldFrame",
    "import_native",
    "OrbitCamera",
    "OrbitScene",
    "RGBDCapture",
    "MultiviewCapture",
    "Visualizer",
    "FrameProvider",
    "GaussianCloud",
    "Geometry",
    "INDEX_DTYPE",
    "MemoryFrameProvider",
    "MeshTexture",
    "NORMAL_DTYPE",
    "PointCloud",
    "POSITION_DTYPE",
    "Representation",
    "Sequence",
    "SequenceView",
    "StreamerDependencyError",
    "TextureImage",
    "TopologyMode",
    "TriangleMesh",
    "UV_DTYPE",
    "available_codecs",
    "available_methods",
    "data",
    "ml",
    "decode",
    "encode",
    "migrate_legacy",
    "compare_meshes",
    "crop",
    "compare_sequences",
    "dtypes",
    "load",
    "load_gaussians",
    "load_orbit",
    "load_rgbd_capture",
    "reconstruct",
    "receive",
    "stream",
    "save",
    "send",
    "trim",
    "unload",
    "visualize",
]
