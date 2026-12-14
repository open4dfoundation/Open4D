from __future__ import annotations

import warnings
from pathlib import Path

import numpy as np
import pytest

import open4d
from open4d import (
    Frame,
    GaussianCloud,
    MemoryFrameProvider,
    MeshTexture,
    PointCloud,
    Sequence,
    TextureImage,
    TopologyMode,
    TriangleMesh,
)
from open4d.codecs import decode_sequence, encode_sequence
from open4d.demo import mesh_sequence
from open4d.edit import _rebase, crop, parse_bbox, parse_rate, parse_time, probe, trim


pytestmark = pytest.mark.cpu

POINT = PointCloud(positions=np.zeros((1, 3)))


def timeline(count, fps=30.0, *, first=0.0, geometry=POINT):
    frames = [Frame(index, first + index / fps, geometry) for index in range(count)]
    return Sequence(MemoryFrameProvider(frames, metadata={"fps": fps}))


def ordinals(sequence, source):
    lookup = {frame.timestamp: ordinal for ordinal, frame in enumerate(source)}
    return [lookup[frame.timestamp] for frame in sequence]


class CountingProvider:
    def __init__(self, frames, **flags):
        self.inner = MemoryFrameProvider(frames, **flags)
        self.reads = 0
        for name in ("metadata", "topology", "has_constant_vertex_count",
                     "has_vertex_correspondence", "allow_nonmonotonic_timestamps"):
            setattr(self, name, getattr(self.inner, name))

    @property
    def frame_count(self):
        return self.inner.frame_count

    @property
    def timestamps(self):
        return self.inner.timestamps

    def get_frame(self, index):
        self.reads += 1
        return self.inner.get_frame(index)


@pytest.mark.parametrize(("text", "seconds"), [
    ("00:05", 5.0), ("1:02:03.5", 3723.5), (".25", 0.25), ("5.", 5.0), ("00:05.", 5.0),
    ("1500ms", 1.5), ("250us", 0.00025), ("2s", 2.0), (" 1.0000019 ", 1.000001), (0.57, 0.57),
])
def test_parse_time_accepts_ffmpeg_syntax(text, seconds):
    assert parse_time(text) == pytest.approx(seconds, abs=1e-12)


@pytest.mark.parametrize("text", [".", "-1", "1e3", "00:60", "1:5:", "00:05ms", "", "1,5", "٣"])
def test_parse_time_rejects_bad_syntax(text):
    with pytest.raises(ValueError):
        parse_time(text)


def test_parse_time_rejects_wrong_types():
    with pytest.raises(TypeError):
        parse_time(True)
    with pytest.raises(ValueError):
        parse_time(-0.5)


def test_parse_rate_and_bbox():
    assert parse_rate("30") == 30
    assert parse_rate("29.97") == 29.97
    assert parse_rate("30000/1001") == 30000 / 1001
    for bad in ("0", "-1", "1/0", "x", "0/5"):
        with pytest.raises(ValueError):
            parse_rate(bad)
    assert parse_bbox("-1, -2, -3, 1, 2, 3") == (-1, -2, -3, 1, 2, 3)
    assert parse_bbox(np.array([0, 0, 0, 0, 0, 0])) == (0,) * 6
    assert parse_bbox((0, 0, 0, 1, 1, 1)) == (0, 0, 0, 1, 1, 1)
    for bad in ("0,0,0,1,1", "0,0,0,nan,1,1", "2,0,0,1,1,1", "0,0,0,1,,1"):
        with pytest.raises(ValueError):
            parse_bbox(bad)
    for bad in (("0", 0, 0, 1, 1, 1), (True, 0, 0, 1, 1, 1), b"0,0,0,1,1,1", 3):
        with pytest.raises(TypeError):
            parse_bbox(bad)


@pytest.mark.parametrize(("count", "start", "end", "duration", "expected"), [
    (600, "00:05", "00:10", None, (150, 299)),
    (600, 1, None, 1, (30, 59)),
    (40, None, None, None, (0, 39)),
    (40, 1, 100, None, (30, 39)),
    (40, None, 0.5, None, (0, 14)),
    (600, "0.1", "0.2", None, (3, 5)),
])
def test_trim_matches_vdmc_vectors(count, start, end, duration, expected):
    source = timeline(count)
    kept = ordinals(trim(source, start, end, duration), source)
    assert (kept[0], kept[-1]) == expected
    assert kept == list(range(expected[0], expected[1] + 1))


def test_trim_duration_wins_over_end_with_warning():
    with pytest.warns(UserWarning, match="duration wins"):
        assert len(trim(timeline(600), 1, 10, 1)) == 30


@pytest.mark.parametrize(("start", "first"), [("1.000999", 30), ("1.001", 30), ("1.001001", 31)])
def test_trim_rational_rate_boundaries(start, first):
    source = timeline(600, 30000 / 1001)
    assert ordinals(trim(source, start), source)[0] == first


@pytest.mark.parametrize(("count", "start", "end", "duration"), [
    (600, 2, 1, None), (600, 2, 2, None), (600, None, None, 0), (40, 2, None, None),
    (600, 0.01, 0.02, None),
])
def test_trim_rejects_empty_or_invalid_windows(count, start, end, duration):
    with pytest.raises(ValueError):
        trim(timeline(count), start, end, duration)


def test_trim_edges_and_identity():
    source = timeline(60, first=2.0)
    last = trim(source, source.timestamps[-1] - source.timestamps[0])
    assert [frame.frame_index for frame in last] == [59]
    assert len(trim(timeline(1), 0)) == 1
    assert len(trim(timeline(10), 0, duration=1e-9)) == 1
    with pytest.raises(ValueError, match="empty"):
        trim(timeline(0), 0)

    kept = trim(source, 0.5, 1)
    assert kept[0].frame_index == 15 and kept[0].timestamp == pytest.approx(2.5)
    assert kept.metadata["fps"] == 30.0
    assert kept.allow_nonmonotonic_timestamps is False
    assert trim(source[10:50], 0.1).allow_nonmonotonic_timestamps is False
    assert len(trim(trim(source, 1), 0, 0.5)) == 15
    with pytest.raises(ValueError, match="nondecreasing"):
        trim(source[::-1], 0)

    rebased = trim(source, 0.5, 1, rebase=True)
    assert [frame.frame_index for frame in rebased][:2] == [0, 1]
    assert rebased.timestamps[0] == 0 and rebased[1].timestamp == pytest.approx(1 / 30)

    source.close()
    assert kept.closed and rebased.closed
    with pytest.raises(RuntimeError):
        kept[0]


def mesh_fixture(**overrides):
    positions = np.array([
        [-1, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0], [5, 5, 5], [6, 5, 5], [5, 6, 5],
    ], dtype=np.float32)
    fields = dict(
        positions=positions,
        triangles=np.array([[0, 1, 2], [1, 3, 2], [4, 5, 6]]),
        colors=np.linspace(0, 1, 21).reshape(7, 3),
        normals=np.tile([0.0, 0.0, 1.0], (7, 1)),
        attributes={
            "w": np.arange(7, dtype=np.float32),
            "f": np.array([10, 11, 12], dtype=np.int32),
            "c": np.arange(9, dtype=np.float32).reshape(9, 1),
        },
        attribute_domains={"w": "vertex", "f": "face", "c": "corner"},
    )
    fields.update(overrides)
    return TriangleMesh(**fields)


def test_crop_mesh_remaps_every_domain():
    pixels = np.zeros((2, 2, 3), dtype=np.uint8)
    texture = MeshTexture(images=(TextureImage(pixels), TextureImage(pixels)),
                          material_ids=np.array([0, 1, 0]))
    corner_uv = np.arange(18, dtype=np.float32).reshape(3, 3, 2) / 18
    mesh = mesh_fixture(texture_coordinates=corner_uv, texture=texture)
    source = Sequence(MemoryFrameProvider([Frame(7, 0.0, mesh, {"file": "a.obj"})]))

    frame = crop(source, (0, 0, 0, 1, 1, 1))[0]
    cropped = frame.geometry
    assert frame.frame_index == 7 and frame.metadata["file"] == "a.obj"
    np.testing.assert_array_equal(cropped.triangles, [[0, 2, 1]])
    np.testing.assert_array_equal(cropped.positions, mesh.positions[[1, 2, 3]])
    np.testing.assert_array_equal(cropped.colors, mesh.colors[[1, 2, 3]])
    np.testing.assert_array_equal(cropped.normals, mesh.normals[[1, 2, 3]])
    np.testing.assert_array_equal(cropped.texture_coordinates, corner_uv[[1]])
    np.testing.assert_array_equal(cropped.attributes["w"], [1, 2, 3])
    np.testing.assert_array_equal(cropped.attributes["f"], [11])
    np.testing.assert_array_equal(cropped.attributes["c"], [[3], [4], [5]])
    assert dict(cropped.attribute_domains) == {"w": "vertex", "f": "face", "c": "corner"}
    np.testing.assert_array_equal(cropped.texture.material_ids, [1])
    assert len(cropped.texture.images) == 2

    vertex_uv = mesh_fixture(texture_coordinates=np.arange(14, dtype=np.float32).reshape(7, 2) / 14)
    vertex_source = Sequence(MemoryFrameProvider([Frame(0, 0.0, vertex_uv)]))
    np.testing.assert_array_equal(
        crop(vertex_source, "0,0,0,1,1,1")[0].geometry.texture_coordinates,
        vertex_uv.texture_coordinates[[1, 2, 3]],
    )
    with pytest.raises(ValueError, match="no triangle of frame 7"):
        crop(source, "0,0,0,0.9,1,1")[0]


def test_crop_point_only_mesh_points_and_gaussians():
    points_mesh = TriangleMesh(positions=np.array([[0.0, 0, 0], [2, 2, 2]]), triangles=np.zeros((0, 3), dtype=int))
    cloud = PointCloud(positions=np.array([[0.0, 0, 0], [2, 2, 2], [0.5, 0.5, 0.5]]),
                       colors=np.eye(3), attributes={"id": np.arange(3)})
    gaussians = GaussianCloud(
        positions=np.array([[0.0, 0, 0], [3, 3, 3]]), scales=np.ones((2, 3)),
        rotations=np.tile([1.0, 0, 0, 0], (2, 1)), opacities=np.array([0.2, 0.8]),
        colors=np.array([[1.0, 0, 0], [0, 1, 0]]), attributes={"sh": np.arange(6.0).reshape(2, 3)},
    )
    box = (-1, -1, -1, 1, 1, 1)
    for geometry, count in ((points_mesh, 1), (cloud, 2), (gaussians, 1)):
        source = Sequence(MemoryFrameProvider([Frame(0, 0.0, geometry)]))
        assert len(crop(source, box)[0].geometry.positions) == count
    cropped = crop(Sequence(MemoryFrameProvider([Frame(0, 0.0, cloud)])), box)[0].geometry
    np.testing.assert_array_equal(cropped.attributes["id"], [0, 2])
    np.testing.assert_array_equal(cropped.colors, cloud.colors[[0, 2]])
    splats = crop(Sequence(MemoryFrameProvider([Frame(0, 0.0, gaussians)])), box)[0].geometry
    assert splats.opacities.tolist() == pytest.approx([0.2])
    np.testing.assert_array_equal(splats.attributes["sh"], [[0, 1, 2]])

    class Pixels:
        representation = open4d.Representation.PIXELS

    source = Sequence(MemoryFrameProvider([Frame(0, 0.0, Pixels())]))
    with pytest.raises(TypeError, match="pixels"):
        crop(source, box)[0]


def tracked(positions_per_frame, **flags):
    triangles = np.array([[0, 1, 2], [1, 3, 2]])
    frames = [
        Frame(index, index / 30, TriangleMesh(positions=np.asarray(positions, dtype=float), triangles=triangles))
        for index, positions in enumerate(positions_per_frame)
    ]
    provider = CountingProvider(frames, **flags)
    return Sequence(provider), provider


QUAD = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]]


def test_crop_keeps_shared_face_set_for_tracked_meshes():
    moved = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [3, 1, 0]]
    source, _ = tracked([QUAD, QUAD, moved])
    with pytest.warns(UserWarning, match="drops up to 1 triangles .* frame 0"):
        result = crop(source, (0, 0, 0, 1, 1, 1))
    assert result.topology is TopologyMode.FIXED
    assert result.has_constant_vertex_count is True
    assert [len(frame.geometry.triangles) for frame in result] == [1, 1, 1]
    assert all(len(frame.geometry.positions) == 3 for frame in result)

    per_frame = crop(source, (0, 0, 0, 1, 1, 1), per_frame=True)
    assert per_frame.topology is TopologyMode.UNKNOWN
    assert [len(frame.geometry.triangles) for frame in per_frame] == [2, 2, 1]


def test_crop_falls_back_or_fails_like_vdmc():
    left = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [9, 9, 9]]
    right = [[9, 9, 9], [1, 0, 0], [0, 1, 0], [1, 1, 0]]
    source, _ = tracked([left, right])
    with pytest.warns(UserWarning, match="no triangle is inside the crop box on every frame"):
        result = crop(source, (0, 0, 0, 1, 1, 1))
    assert result.topology is TopologyMode.UNKNOWN
    assert [len(frame.geometry.triangles) for frame in result] == [1, 1]

    source, _ = tracked([QUAD, [[9, 9, 9]] * 4])
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(ValueError, match="frame 1"):
            crop(source, (0, 0, 0, 1, 1, 1))


def test_crop_stops_scanning_when_connectivity_differs():
    meshes = [TriangleMesh(positions=np.array(QUAD, dtype=float), triangles=np.array(triangles))
              for triangles in ([[0, 1, 2]], [[1, 3, 2]], [[0, 1, 2]], [[0, 1, 2]])]
    provider = CountingProvider([Frame(i, i / 30, mesh) for i, mesh in enumerate(meshes)])
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        crop(Sequence(provider), (0, 0, 0, 1, 1, 1))
    assert provider.reads == 2

    source, provider = tracked([QUAD, QUAD], has_vertex_correspondence=False)
    assert crop(source, (0, 0, 0, 1, 1, 1)).topology is TopologyMode.UNKNOWN
    assert provider.reads == 0
    source, provider = tracked([QUAD, QUAD])
    crop(source, (0, 0, 0, 1, 1, 1), per_frame=True)
    assert provider.reads == 0


def test_trim_and_crop_round_trip_through_npz(tmp_path):
    with mesh_sequence(side=6, frames=20, fps=10) as source:
        edited = crop(trim(source, "0.5", duration="1"), (-0.5, -0.5, -1, 0.5, 0.5, 1))
        expected = [frame.geometry for frame in edited]
        path = encode_sequence(edited, tmp_path / "edited.o4d", codec="npz")
        with decode_sequence(path) as decoded:
            assert [frame.frame_index for frame in decoded] == list(range(5, 15))
            assert decoded.timestamps == pytest.approx([index / 10 for index in range(5, 15)])
            assert decoded.topology is TopologyMode.FIXED
            for frame, mesh in zip(decoded, expected):
                np.testing.assert_array_equal(frame.geometry.triangles, mesh.triangles)
                np.testing.assert_array_equal(frame.geometry.positions, mesh.positions)

        rebased = _rebase(edited)
        assert rebased[0].frame_index == 0 and rebased.timestamps[0] == 0


def test_probe_reports_selection_without_raising():
    source, _ = tracked([QUAD, QUAD, [[9, 9, 9]] * 4])
    report = probe(source, end=0.05, bbox=(0, 0, 0, 1, 1, 1))
    assert report["kept"]["frame_count"] == 2
    assert report["kept"]["last_frame_index"] == 1
    assert report["bounds"] == [0, 0, 0, 1, 1, 0]
    assert report["crop"]["shared"] == 2
    assert [record["inside"] for record in report["frames"]] == [2, 2]

    full = probe(source, bbox=(0, 0, 0, 1, 1, 1))
    assert full["crop"]["empty_frames"] == [2]
    assert probe(source)["elements"] == {"min": 2, "max": 2}
    assert "crop" not in probe(source)


def test_edited_sequence_reaches_the_vdmc_adapter(tmp_path, monkeypatch):
    import open4d.codecs.vdmc as implementation

    executable = tmp_path / "native"
    executable.write_text("native test double", encoding="ascii")
    executable.chmod(0o700)
    staged = []

    def native_call(command, label):
        options = dict(item[2:].split("=", 1) for item in command[1:] if "=" in item)
        assert options["startFrameIndex"] == "0"
        for ordinal in range(int(options["frameCount"])):
            text = Path(options["srcMesh"].replace("%06d", f"{ordinal:06d}")).read_text()
            staged.append(sum(line.startswith("f ") for line in text.splitlines()))
        Path(options["compressed"]).write_bytes(b"stream")

    monkeypatch.setattr(implementation, "_run", native_call)
    with mesh_sequence(side=6, frames=20, fps=10) as source:
        edited = crop(trim(source, 0.5, duration=0.3), (-0.5, -0.5, -1, 0.5, 0.5, 1))
        triangles = len(edited[0].geometry.triangles)
        implementation.O4DCodec("vdmc").encode(edited, tmp_path / "edited.o4d", encoder=executable)
    assert staged == [triangles] * 3


def test_crop_handles_zero_width_corner_attributes_and_copies_triangles():
    mesh = mesh_fixture(attributes={"z": np.zeros((9, 0), dtype=np.float32)},
                        attribute_domains={"z": "corner"})
    source = Sequence(MemoryFrameProvider([Frame(0, 0.0, mesh)]))
    assert crop(source, (0, 0, 0, 1, 1, 1))[0].geometry.attributes["z"].shape == (3, 0)

    tracked_source, _ = tracked([QUAD, QUAD])
    result = crop(tracked_source, (0, 0, 0, 1, 1, 1))
    first = result[0].geometry.triangles
    first[:] = 0
    assert result[1].geometry.triangles.any()


def test_trim_bounds_match_vdmc_at_decimal_rates():
    source = timeline(30, 29.97)
    # 7 / 29.97 = 0.2335669002 s is just before the 0.233567 s bound: V-DMC
    # computes ceil(0.233567 * 29.97) = 8.
    assert ordinals(trim(source, "0.233567"), source)[0] == 8
    assert ordinals(trim(source, 0, "0.233567"), source)[-1] == 7


def test_trim_of_a_changing_sequence_can_be_cropped_as_tracked():
    triangles = ([[0, 1, 2]], [[0, 1, 2]], [[1, 3, 2]])
    frames = [Frame(i, i / 30, TriangleMesh(positions=np.array(QUAD, dtype=float),
                                            triangles=np.array(t)))
              for i, t in enumerate(triangles)]
    source = Sequence(MemoryFrameProvider(frames, topology=TopologyMode.CHANGING))
    clip = trim(source, 0, 0.05)
    assert clip.topology is TopologyMode.UNKNOWN
    assert crop(clip, (0, 0, 0, 1, 1, 1)).topology is TopologyMode.FIXED
    assert trim(source, 0).topology is TopologyMode.CHANGING


def test_trim_slack_stays_small_on_epoch_timestamps_and_huge_ends():
    epoch = timeline(20, 1000.0, first=1.7e9)
    assert ordinals(trim(epoch, "5ms", "10ms"), epoch) == [5, 6, 7, 8, 9]
    assert ordinals(trim(epoch, 0, "1.5ms"), epoch) == [0, 1]
    source = timeline(60)
    assert ordinals(trim(source, 1, 1e12), source)[0] == 30
    with pytest.raises(ValueError, match="past the last frame"):
        trim(source, 500, 1e15)
    with pytest.raises(ValueError, match="too large"):
        parse_time(10 ** 400)
