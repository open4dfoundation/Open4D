"""The open4d command line interface."""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import re
import sys

from . import load, save
from ._api import _USD_SUFFIXES, _codec_suffixes
from .codecs import CodecError
from .codecs._o4d_format import is_mesh_profile, probe_codec
from .core import Sequence
from .data._cli import register as _register_data, run as _run_data
from .demo import write_demo
from .io import Open4DError
from .native import NativeSequence

_EDIT_COMMANDS = ("trim", "crop", "probe")


class _UsageError(ValueError):
    """An argument combination the subcommand rejects (exit status 2)."""


def _positive_integer(value: str) -> int:
    try:
        result = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be a positive integer") from error
    if result < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return result


def _side(value: str) -> int:
    result = _positive_integer(value)
    if result < 2:
        raise argparse.ArgumentTypeError("must be at least 2")
    return result


def _positive_float(value: str) -> float:
    try:
        result = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be a finite positive number") from error
    if not math.isfinite(result) or result <= 0:
        raise argparse.ArgumentTypeError("must be a finite positive number")
    return result


def _source_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("source", type=Path, help="mesh file, frame directory, or supported sequence file")
    parser.add_argument("--format", help="select an input mesh format, for example ply or obj")
    parser.add_argument(
        "--input-fps", type=_positive_float,
        help="set imported timing for sources without stored timestamps (default: 30)",
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="open4d", description="Generate, inspect, and view 4D geometry sequences.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    _register_data(commands)
    from .codecs._backends._cli import register as register_backends
    register_backends(commands)
    demo = commands.add_parser("demo", help="generate a shareable PLY wave animation")
    demo.add_argument(
        "destination", nargs="?", type=Path, default=Path("open4d-demo"),
        help="new output folder (default: open4d-demo)",
    )
    demo.add_argument("--side", type=_side, default=24, help="vertices per grid edge (default: 24)")
    demo.add_argument("--frames", type=_positive_integer, default=60, help="frame count (default: 60)")
    demo.add_argument("--fps", type=_positive_float, default=30.0, help="sample frame rate (default: 30)")

    inspect = commands.add_parser(
        "inspect", help="report timing and geometry, or an O4D header without decoding",
        description="Report timing, topology, and the first decoded frame. "
        "O4D files and O4D USD prims are summarized from their header without decoding; "
        "other encoded formats decode the whole sequence when opened.",
    )
    _source_arguments(inspect)
    inspect.add_argument("--json", action="store_true", help="print a JSON summary")
    inspect.add_argument(
        "--decode", action="store_true",
        help="also decode an O4D mesh profile for topology and first-frame geometry "
        "(needs the codec's native backend)",
    )

    view = commands.add_parser(
        "view", help="open the interactive viewer (requires open4d[player])",
        description="Play a sequence. Install open4d[player] first. "
        "Drag to orbit, scroll to zoom, space to pause, arrows to step, and q to quit.",
    )
    _source_arguments(view)
    view.add_argument("--fps", type=_positive_float, help="playback frame rate")
    view.add_argument("--up", choices=("x", "y", "z"), help="source up axis; uses recorded metadata, otherwise z")
    view.add_argument("--stride", type=_positive_integer, default=1, help="display every Nth frame")
    view.add_argument("--width", type=_positive_integer, default=960, help="window width in pixels")
    view.add_argument("--height", type=_positive_integer, default=960, help="window height in pixels")
    view.add_argument("--wireframe", action="store_true", help="also draw triangle edges")

    for name, summary in (
        ("trim", "cut a sequence by time (ffmpeg-style -ss/-to/-t), then write it"),
        ("crop", "keep the geometry inside a 3D box, then write it"),
        ("probe", "report what trim and crop would keep, without writing"),
    ):
        _edit_arguments(commands, name, summary)
    return parser


def _rate(value: str) -> float:
    from .edit import parse_rate

    try:
        return parse_rate(value)
    except (TypeError, ValueError) as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _edit_arguments(commands, name: str, summary: str) -> None:
    writes = name != "probe"
    parser = commands.add_parser(
        name, help=summary, allow_abbrev=False,
        description=f"{summary[0].upper()}{summary[1:]}. Times are measured from the first "
        "frame and keep start <= t < end. The box keeps triangles whose three vertices are "
        "inside it, and points or Gaussian centres inside it. trim and crop accept each "
        "other's options.",
    )
    parser.set_defaults(edit_parser=parser)
    parser.add_argument("-i", "--input", dest="source", type=Path, required=True,
                        help="mesh file, frame directory, or O4D file")
    if writes:
        parser.add_argument("-o", "--output", type=Path, required=True,
                            help="new frame directory, or a codec file such as out.o4d")
    parser.add_argument("-ss", "--ss", dest="start", metavar="TIME",
                        help="start time: [HH:]MM:SS[.frac] or seconds[.frac][s|ms|us]")
    parser.add_argument("-to", "--to", dest="end", metavar="TIME", help="end time (exclusive)")
    parser.add_argument("-t", "--duration", dest="duration", metavar="TIME",
                        help="duration; wins over -to")
    parser.add_argument("--crop-bbox", dest="bbox", metavar="XMIN,YMIN,ZMIN,XMAX,YMAX,ZMAX",
                        help="inclusive crop box")
    parser.add_argument("--crop-per-frame", action="store_true",
                        help="crop each frame on its own instead of keeping one face set "
                        "for a tracked mesh")
    parser.add_argument("--format", help="select an input mesh format, for example ply or obj")
    parser.add_argument("-r", "--input-fps", dest="input_fps", type=_rate, metavar="RATE",
                        help="frame rate for sources without stored timestamps, "
                        "for example 30 or 30000/1001 (default: 30)")
    parser.add_argument("--textures", action="store_true",
                        help="load OBJ texture images (materials must reference map_Kd images)")
    if writes:
        parser.add_argument("--codec", help="codec for a codec-file output (.o4d defaults to npz)")
        parser.add_argument("--codec-option", dest="codec_options", action="append", default=[],
                            metavar="KEY=VALUE", help="codec option; VALUE is read as JSON "
                            "when it parses, else as a string (repeatable)")
        parser.add_argument("--output-format", choices=("obj", "ply"),
                            help="frame format for a directory output")
        parser.add_argument("--keep-timestamps", action="store_true",
                            help="keep source frame indices and timestamps; by default the "
                            "output is renumbered from frame 0 at time 0, even after a crop alone")
        parser.add_argument("-y", "--overwrite", action="store_true",
                            help="replace an existing output")
    else:
        parser.add_argument("--json", action="store_true", help="print a JSON report")


def _inspect(sequence: Sequence, source: Path) -> dict:
    timestamps = sequence.timestamps
    info = {
        "source": str(source.absolute()),
        "frame_count": len(sequence),
        "fps": sequence.fps,
        "first_timestamp": timestamps[0] if timestamps else None,
        "last_timestamp": timestamps[-1] if timestamps else None,
        "timestamp_span_seconds": sequence.duration,
        "topology": sequence.topology.value,
        "has_constant_vertex_count": sequence.has_constant_vertex_count,
        "has_vertex_correspondence": sequence.has_vertex_correspondence,
        "first_frame": None,
    }
    if len(sequence):
        first = sequence[0]
        geometry = first.geometry
        info["first_frame"] = {
            "index": first.frame_index,
            "vertices": len(geometry.positions),
            "triangles": len(geometry.triangles),
            "attributes": ["positions", "triangles"] + [
                name for name in ("normals", "colors", "texture_coordinates")
                if getattr(geometry, name) is not None
            ] + sorted(geometry.attributes),
        }
    return info


def _container(source: Path) -> NativeSequence | None:
    """Open a standalone O4D or an O4D USD prim without decoding its payloads."""
    suffix = source.suffix.lower()
    if not source.is_file():
        return None
    if suffix == ".o4d" and probe_codec(source) is not None:
        return NativeSequence(source)
    if suffix in (".usd", ".usda", ".usdc"):
        from .io._native_usd import is_native_usd, read_native_usd

        if is_native_usd(source):
            return read_native_usd(source)
    return None


def _summary(native: NativeSequence, source: Path) -> dict:
    manifest, files = native.manifest, native.manifest["files"]
    summary = {
        "format": "o4d" if source.suffix.lower() == ".o4d" else "usd",
        "schema": manifest["schema"],
        "codec": native.codec,
        "representation": native.representation,
        "dependency_mode": manifest["dependency_mode"],
        "decodes_to_mesh": is_mesh_profile(native.path),
        "payload_files": len(files),
        "payload_bytes": sum(record["size"] for record in files),
        "stream_bytes": native.path.stat().st_size,
        "file_bytes": source.stat().st_size,
    }
    if native.codec == "frames":
        summary["frame_representation"] = manifest["native"]["representation"]
    return summary


def _stores(container: dict) -> str:
    representation = container["representation"]
    if "frame_representation" in container:
        representation += f" ({container['frame_representation']})"
    return representation


def _header(native: NativeSequence, source: Path, container: dict) -> dict:
    # Timing follows Sequence.fps and Sequence.duration.
    timestamps, count = native.timestamps, len(native)
    span = abs(timestamps[-1] - timestamps[0]) if count > 1 else 0.0
    return {
        "source": str(source.absolute()),
        "frame_count": count,
        "fps": (count - 1) / span if count > 1 and span > 0 else None,
        "first_timestamp": timestamps[0],
        "last_timestamp": timestamps[-1],
        "timestamp_span_seconds": span,
        "container": container,
    }


def _size(value: float) -> str:
    if value < 1000:
        return f"{value} bytes"
    for unit in ("kB", "MB", "GB", "TB"):
        value /= 1000
        if value < 1000 or unit == "TB":
            return f"{value:.1f} {unit}"


def _report(info: dict) -> None:
    print(f"Source: {info['source']}")
    container = info.get("container")
    if container is not None:
        kind = "O4D" if container["format"] == "o4d" else "O4D in USD"
        print(f"Container: {kind}, codec {container['codec']}, {_stores(container)}")
        print(f"Dependencies: {container['dependency_mode']}")
        print(f"Payload: {container['payload_files']} files, {_size(container['payload_bytes'])} "
              f"(file {_size(container['file_bytes'])})")
    print(f"Frames: {info['frame_count']}")
    fps = info["fps"]
    print(f"FPS (average): {fps:g}" if fps is not None else "FPS: unknown or static")
    print(f"Timestamp span: {info['timestamp_span_seconds']:g} seconds (first to last frame)")
    if "topology" not in info:
        if container["decodes_to_mesh"]:
            print("Geometry: not decoded; pass --decode for topology and the first frame")
        return
    print(f"Topology: {info['topology']}")
    correspondence = info["has_vertex_correspondence"]
    print(f"Vertex correspondence: {correspondence if correspondence is not None else 'unknown'}")
    first = info["first_frame"]
    if first is not None:
        print(f"First frame #{first['index']}: {first['vertices']} vertices, {first['triangles']} triangles")
        print(f"Attributes: {', '.join(first['attributes'])}")


def _print(info: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(info, indent=2, allow_nan=False))
    else:
        _report(info)


def _run(args: argparse.Namespace, source: Path, native: NativeSequence | None) -> int:
    decode = args.command == "view" or args.decode
    container = None if native is None else _summary(native, source)
    if container is not None:
        if args.format is not None or args.input_fps is not None:
            raise TypeError("O4D stores its own representation and timestamps; omit --format and --input-fps")
        array_preview = args.command == "view" and container["representation"] == "geometry_sequence"
        if decode and not container["decodes_to_mesh"] and not array_preview:
            reader = "the viewer shows" if args.command == "view" else "--decode reports"
            raise ValueError(f"{native.codec} stores {_stores(container)}; {reader} triangle meshes")
        if not decode:
            _print(_header(native, source, container), args.json)
            return 0
    if args.command == "view":
        # Check optional dependencies before an expensive codec decode.
        from .visualization import _qt, visualize

        _qt.check_available()
    target = source if native is None else native.path
    with load(target, format=args.format, fps=args.input_fps) as sequence:
        if not isinstance(sequence, Sequence):
            raise ValueError("this command takes mesh sequences; use the native renderer for Gaussian or field data")
        if args.command == "inspect":
            info = _inspect(sequence, source)
            if container is not None:
                info["container"] = container
            _print(info, args.json)
        else:
            visualize(
                sequence, fps=args.fps, up=args.up, stride=args.stride,
                width=args.width, height=args.height, wireframe=args.wireframe,
            )
    return 0


def _edit_argv(argv: list[str]) -> list[str]:
    """Let ``--crop-bbox -1,-2,...`` through argparse, which reads it as an option."""
    if not argv or argv[0] not in _EDIT_COMMANDS:
        return argv
    result: list[str] = []
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--":
            result.extend(argv[index:])
            break
        following = argv[index + 1] if index + 1 < len(argv) else None
        if token == "--crop-bbox" and following is not None and re.match(r"-[0-9.]", following):
            result.append(f"--crop-bbox={following}")
            index += 2
            continue
        result.append(token)
        index += 1
    return result


def _codec_option_values(items: list[str]) -> dict:
    options = {}
    for item in items:
        key, separator, text = item.partition("=")
        if not separator or not key.strip():
            raise _UsageError(f"--codec-option needs KEY=VALUE; got {item!r}")
        try:
            value = json.loads(text, parse_constant=lambda constant: constant)
        except json.JSONDecodeError:
            value = text
        options[key.strip()] = value
    return options


def _replaces_source(source: Path, output: Path) -> bool:
    pairs = (
        (Path(os.path.abspath(source)), Path(os.path.abspath(output))),
        (source.resolve(), output.resolve()),
    )
    if any(out == src or out in src.parents for src, out in pairs):
        return True
    # Case-insensitive volumes and hard links: compare file identity too.
    if output.exists():
        resolved = source.resolve()
        return any(candidate.exists() and os.path.samefile(output, candidate)
                   for candidate in (resolved, *resolved.parents))
    return False


def _edit_output(args: argparse.Namespace, source: Path) -> tuple[Path, str | None, dict]:
    """Validate the destination before anything is decoded."""
    from .codecs import codec_info
    from .codecs._native_profiles import NEURAL_CODECS
    from .io._api import _FRAME_READERS

    output = args.output.expanduser()
    suffix = output.suffix.lower()
    if suffix in _USD_SUFFIXES:
        raise _UsageError("USD output is not available here (it drops textures); write .o4d instead")
    suffixes = _codec_suffixes()
    codec = args.codec
    if codec is not None or suffix in suffixes:
        if args.output_format is not None:
            raise _UsageError("--output-format applies to a directory output, not a codec file")
        if codec is None:
            matches = suffixes[suffix]
            if suffix == ".o4d":
                codec = "npz"
            elif len(matches) == 1:
                codec = matches[0]
            else:
                raise _UsageError(f"several codecs write {suffix}; pass --codec")
        if codec in NEURAL_CODECS:
            raise ValueError(f"{codec} encodes native runs, not decoded frames")
        info = codec_info(codec, resolve=True)
        if info.representation not in ("triangle_mesh", "geometry_sequence"):
            raise ValueError(f"{codec} encodes {info.representation}, not decoded frame sequences")
        if suffix not in info.suffixes:
            raise _UsageError(f"{codec} writes {', '.join(info.suffixes)} files; got {output.name!r}")
    else:
        if args.codec_options:
            raise _UsageError("--codec-option applies to a codec file output")
        if suffix in _FRAME_READERS:
            raise _UsageError(f"{output.name!r} is a single mesh file; use a folder or a codec file")
    options = _codec_option_values(args.codec_options)
    if _replaces_source(source, output):
        raise ValueError("the output would replace the input; choose another path")
    if output.exists() and not args.overwrite:
        raise FileExistsError(f"output already exists (pass -y to replace it): {output}")
    return output, codec, options


def _folder_format(args: argparse.Namespace, sequence: Sequence, first) -> str:
    from .core import TriangleMesh
    from .io._api import _OUTPUT_FIELDS

    if not isinstance(first, TriangleMesh):
        raise ValueError(
            f"frame folders hold triangle meshes, not {first.representation.value}; "
            "write a codec file such as out.o4d"
        )
    present = {"positions", "triangles", *first.attributes}
    present.update(name for name in ("colors", "normals", "texture_coordinates", "texture")
                   if getattr(first, name) is not None)
    source_format = str(sequence.metadata.get("format", "")).lstrip(".")
    if args.output_format is not None:
        fmt = args.output_format
    elif source_format in ("obj", "ply") and present <= _OUTPUT_FIELDS[f".{source_format}"]:
        fmt = source_format
    elif first.texture_coordinates is not None or first.texture is not None:
        fmt = "obj"
    else:
        fmt = "ply"
    unsupported = sorted(present - _OUTPUT_FIELDS[f".{fmt}"])
    if unsupported:
        raise ValueError(
            f".{fmt} frames cannot hold {', '.join(unsupported)}; "
            "choose --output-format or write a codec file such as out.o4d"
        )
    return fmt


def _probe_report(report: dict) -> None:
    source, kept = report["source"], report["kept"]
    print(f"Source: {source['frame_count']} frames, timestamps "
          f"{source['first_timestamp']:g} to {source['last_timestamp']:g} s")
    print(f"Kept: {kept['frame_count']} frames, #{kept['first_frame_index']} to "
          f"#{kept['last_frame_index']}, {kept['start']:g} to {kept['end']:g} s from the first frame")
    kinds = sorted({record["elements"] for record in report["frames"]})
    elements = report["elements"]
    print(f"Elements: {elements['min']} to {elements['max']} {'/'.join(kinds)} per frame")
    bounds = report["bounds"]
    if bounds is not None:
        print("Bounds: " + ",".join(f"{value:g}" for value in bounds))
    crop = report.get("crop")
    if crop is None:
        return
    inside = [record["inside"] for record in report["frames"]]
    print(f"Inside box: {min(inside)} to {max(inside)} per frame")
    if crop["shared"] is not None:
        print(f"Shared face set: {crop['shared']} triangles on every frame")
    if crop["empty_frames"]:
        print("Empty after crop: frames " + ", ".join(f"#{index}" for index in crop["empty_frames"]))


def _run_edit(args: argparse.Namespace) -> int:
    from .edit import _rebase, crop, parse_bbox, parse_time, probe, trim

    source = args.source.expanduser()
    if not source.exists():
        raise FileNotFoundError(f"sequence source does not exist: {source}")
    # Check the selection before a codec spends time decoding the input.
    start, end, duration = (None if value is None else parse_time(value)
                            for value in (args.start, args.end, args.duration))
    if duration is not None and duration <= 0:
        raise ValueError("duration must be positive")
    if duration is None and end is not None and end <= (start or 0.0):
        raise ValueError(f"end ({end:g} s) must be after start ({start or 0.0:g} s)")
    if args.bbox is not None:
        parse_bbox(args.bbox)
    output = codec = options = None
    if args.command != "probe":
        output, codec, options = _edit_output(args, source)
    native = _container(source)
    try:
        load_options = None
        if native is not None:
            if args.format is not None or args.input_fps is not None or args.textures:
                raise TypeError("O4D stores its own representation and timestamps; "
                                "omit --format, --input-fps and --textures")
            container = _summary(native, source)
            if not container["decodes_to_mesh"] and container["representation"] != "geometry_sequence":
                raise ValueError(f"{native.codec} stores {_stores(container)}; "
                                 "trim, crop and probe take decoded frames")
            target = native.path
        else:
            target = source
            if args.textures:
                if ((source.is_file() and source.suffix.lower() in (*_USD_SUFFIXES, *_codec_suffixes()))
                        or str(args.format or "").lower().lstrip(".") in ("usd", "usda", "usdc", "usdz")):
                    raise TypeError("--textures applies to OBJ meshes and frame folders")
                load_options = {"textures": True}
        loaded = load(target, format=args.format, fps=args.input_fps, options=load_options)
        if not isinstance(loaded, Sequence):
            close = getattr(loaded, "close", None)
            if callable(close):
                close()
            raise ValueError(f"trim, crop and probe take decoded frame sequences; "
                             f"{source.name} loads as {type(loaded).__name__}")
        with loaded as sequence:
            times = {"start": args.start, "end": args.end, "duration": args.duration}
            if args.command == "probe":
                report = probe(sequence, **times, bbox=args.bbox, per_frame=args.crop_per_frame)
                if args.json:
                    print(json.dumps(report, indent=2, allow_nan=False))
                else:
                    _probe_report(report)
                return 0
            edited = sequence
            if any(value is not None for value in times.values()):
                edited = trim(edited, **times)
            # Check the destination against the first kept frame before a crop
            # scans every frame.
            first = edited[0].geometry if len(edited) else None
            fmt = None
            if codec is None and first is not None:
                fmt = _folder_format(args, sequence, first)
            elif codec is not None and first is not None:
                from .codecs import codec_info
                from .core import TriangleMesh

                if (codec_info(codec, resolve=True).representation == "triangle_mesh"
                        and not isinstance(first, TriangleMesh)):
                    raise ValueError(f"{codec} encodes triangle meshes, not "
                                     f"{first.representation.value}; use the npz codec")
            if args.bbox is not None:
                edited = crop(edited, args.bbox, per_frame=args.crop_per_frame)
            if not args.keep_timestamps:
                edited = _rebase(edited)
            if codec is not None:
                path = save(edited, output, codec=codec, overwrite=args.overwrite, options=options)
            else:
                from .io import write_sequence

                path = write_sequence(edited, output, format=fmt, overwrite=args.overwrite)
            print(f"Wrote {path}: {len(edited)} frames, {edited.duration:g} s")
            return 0
    finally:
        if native is not None:
            native.close()


def main(argv: list[str] | None = None) -> int:
    argv = _edit_argv(list(sys.argv[1:] if argv is None else argv))
    args = _parser().parse_args(argv)
    if args.command in _EDIT_COMMANDS:
        if args.command == "trim" and all(
                value is None for value in (args.start, args.end, args.duration)):
            args.edit_parser.error("trim needs at least one of -ss, -to and -t")
        if args.command == "crop" and args.bbox is None:
            args.edit_parser.error("crop needs --crop-bbox")
        if args.crop_per_frame and args.bbox is None:
            args.edit_parser.error("--crop-per-frame needs --crop-bbox")
        try:
            return _run_edit(args)
        except _UsageError as error:
            args.edit_parser.error(str(error))
        except (Open4DError, CodecError, ImportError, OSError, ValueError, TypeError) as error:
            print(f"open4d: {error}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            return 130
    if args.command == "data":
        return _run_data(args)
    if args.command == "backend":
        from .codecs._backends._cli import run as run_backend
        return run_backend(args)
    try:
        if args.command == "demo":
            path = write_demo(args.destination, side=args.side, frames=args.frames, fps=args.fps)
            print(f"Created {args.frames} PLY frames at {args.fps:g} fps: {path}")
            print(f'Inspect: open4d inspect "{path}"')
            print(f'Play:    open4d view "{path}"  (requires open4d[player])')
            return 0

        source = args.source.expanduser()
        if not source.exists():
            raise FileNotFoundError(f"sequence source does not exist: {source}")
        native = _container(source)
        try:
            return _run(args, source, native)
        finally:
            if native is not None:
                native.close()
    except (Open4DError, CodecError, ImportError, OSError, ValueError, TypeError) as error:
        print(f"open4d: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
