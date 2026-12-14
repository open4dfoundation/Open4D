import numpy as np
import pytest

import arapcuda
from test_tracker import moving_box, HALF

pytestmark = pytest.mark.skipif(arapcuda.device_count() == 0, reason="needs a CUDA device")


def tracked(frames=6, centers=120, res=48):
    meshes = [(v, f) for v, f, _, _ in moving_box(frames)]
    c, _ = arapcuda.track(meshes, centers=centers, grid_resolution=res)
    return meshes, c


def test_improve_filters_and_lowers_energy():
    meshes, c = tracked()
    r = arapcuda.improve(meshes, c, grid_resolution=48, filter_count=4, rounds=2, max_iterations=10)
    assert r["centers"].shape == (6, 120 - 8, 3)
    assert r["transforms"].shape == (6, 120 - 8, 3, 4)
    removed = np.concatenate([rd["removed"] for rd in r["rounds"]])
    assert len(set(removed.tolist())) == 8
    assert set(r["kept"].tolist()) == set(range(120)) - set(removed.tolist())
    for rd in r["rounds"]:
        e = rd["energy"]
        assert len(e) == rd["iterations"] + 1
        assert np.all(np.diff(e) < 0)          # every accepted step lowers the energy
    # kept centers still sit inside the moving box
    voxel = 2 * HALF.max() / 48
    for k, (v, f, R, t) in enumerate(moving_box(6)):
        local = (r["centers"][k] - t) @ R
        assert np.all(np.abs(local) <= HALF + 2 * voxel)
    assert np.allclose(np.linalg.det(r["transforms"][1:, :, :, :3]), 1, atol=1e-4)


def test_improve_first_frame_fixed():
    meshes, c = tracked(4)
    r = arapcuda.improve(meshes, c, grid_resolution=48, filter_count=0, max_iterations=5, first_frame_fixed=True)
    assert np.array_equal(r["centers"][0], c[0])


def test_improve_deterministic():
    meshes, c = tracked(4)
    a = arapcuda.improve(meshes, c, grid_resolution=48, max_iterations=5)
    b = arapcuda.improve(meshes, c, grid_resolution=48, max_iterations=5)
    assert np.array_equal(a["centers"], b["centers"])


def test_improve_bad_input():
    meshes, c = tracked(3)
    with pytest.raises(ValueError):
        arapcuda.improve(meshes[:2], c)
    with pytest.raises(TypeError):
        arapcuda.improve(meshes, c, rounds_=1)
    with pytest.raises(ValueError):
        arapcuda.improve(meshes, c, grid_resolution=48, filter_count=60, rounds=2)
