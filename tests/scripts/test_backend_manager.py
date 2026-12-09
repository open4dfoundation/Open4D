from io import StringIO
import json
from pathlib import Path
import subprocess
import sys

import pytest

from open4d.codecs._backends import _manager, _recipe, _registry


def test_recipe_catalog_is_pinned_or_explicitly_attach_only():
    for name in _recipe.names():
        recipe = _recipe.load(name)
        for profile in recipe["profiles"].values():
            assert all(len(source["commit"]) == 40 for source in profile.get("sources", []))


def test_attach_changes_runtime_lookup_and_doctor_checks_it(tmp_path, monkeypatch):
    from open4d._research_paths import default_runtime, managed_python
    source = tmp_path / "source"
    source.mkdir()
    (source / "compress.py").write_text("# fixture\n")
    store = tmp_path / "store"
    monkeypatch.setenv("OPEN4D_BACKEND_HOME", str(store))
    monkeypatch.delenv("OPEN4D_RESEARCH_ROOT", raising=False)
    result = _manager.attach("qndf", source, python=sys.executable)
    assert result["ok"] and not result["runtime_verified"]
    assert default_runtime("qndf") == source
    assert Path(managed_python("qndf")).samefile(sys.executable)
    source.rename(tmp_path / "gone")
    assert not _manager.doctor("qndf")["ok"]


def test_build_failure_is_not_registered(tmp_path, monkeypatch):
    recipe = _recipe.load("draco")
    recipe = {k: v for k, v in recipe.items() if not k.startswith("_")}
    import platform
    recipe["profiles"] = {"test": {"platform": {"system": platform.system(), "machine": [platform.machine()]},
         "unresolved": [], "steps": [{"name": "fail", "argv": ["{python}", "-c", "raise SystemExit(8)"]}]}}
    recipe_path = tmp_path / "recipe.json"
    recipe_path.write_text(json.dumps(recipe))
    store = tmp_path / "store"
    with pytest.raises(_recipe.RecipeError, match="command failed"):
        _manager.install("draco", recipe_path=recipe_path, store=store, accept_license=True)
    assert _registry.load(store)["backends"] == {}
    assert not (store / ".install.lock").exists()
    assert not list(store.glob(".draco-*"))


def test_tampered_binary_fails_doctor(tmp_path):
    binary = tmp_path / "tool"
    binary.write_bytes(b"original runtime")
    _registry.record({"name": "draco", "state": "installed", "components": {"draco": str(tmp_path)},
                      "hashes": {str(binary): _recipe.file_digest(binary)}}, tmp_path / "store")
    binary.write_bytes(b"modified runtime")
    assert not _manager.doctor("draco", store=tmp_path / "store")["ok"]


def test_install_streams_output_before_command_finishes(tmp_path):
    marker = tmp_path / "output-seen"

    class Terminal(StringIO):
        def write(self, text):
            if "compiling mesh" in text:
                marker.touch()
            return super().write(text)

    terminal = Terminal()
    path = tmp_path / "install.log"
    script = """
import os, sys, time
print("compiling mesh", flush=True)
while not os.path.exists(sys.argv[1]):
    time.sleep(0.02)
print("linking encoder", file=sys.stderr)
"""
    with _manager._install_log(path, terminal) as log:
        _manager._run([sys.executable, "-c", script, marker], log=log, timeout=5)
    assert terminal.getvalue() == path.read_text() == "compiling mesh\nlinking encoder\n"


def test_terminal_bar_handles_split_git_and_cmake_updates():
    from open4d.codecs._backends._progress import TerminalProgress

    stream = StringIO()
    bar = TerminalProgress(stream)
    bar.write("[0/3 steps] Fetching lib\nReceiving obje")
    bar.write("cts:  50% (1/2)\r[1/3 steps] Running compile\n[ 25%] Building mesh\n")
    bar.write("[2/3 steps] Verifying build\n[3/3 steps] Registered backend")
    bar.finish()
    assert "[##########----------]  50% | Fetching lib" in stream.getvalue()
    assert "[#####---------------]  25% | CMake target" in stream.getvalue()
    assert "[####################] 3/3 steps | Registered backend" in stream.getvalue()


def test_reinstall_builds_before_replacing_working_backend(tmp_path, monkeypatch):
    import platform

    recipe = _recipe.load("vdmc")
    recipe = {k: v for k, v in recipe.items() if not k.startswith("_")}
    recipe.pop("smoke")
    recipe["components"] = {"vdmc": "bin"}
    recipe["profiles"] = {"test": {
        "platform": {"system": platform.system(), "machine": [platform.machine()]},
        "unresolved": [],
        "steps": [{"name": "compile", "argv": [
            "{python}", "-c", "from pathlib import Path; Path('bin').mkdir()",
        ]}],
    }}
    recipe_path = tmp_path / "recipe.json"
    recipe_path.write_text(json.dumps(recipe))
    store = tmp_path / "store"
    options = dict(recipe_path=recipe_path, store=store, accept_license=True)
    first = _manager.install("vdmc", **options)
    old_dir = Path(first["components"]["vdmc"])
    with monkeypatch.context() as patch:
        def failed_verification(*args):
            assert old_dir.is_dir()
            assert _manager.doctor("vdmc", store=store) == first
            raise _recipe.RecipeError("failed verification")

        patch.setattr(_manager, "_smoke", failed_verification)
        with pytest.raises(_recipe.RecipeError, match="failed verification"):
            _manager.install("vdmc", reinstall=True, **options)
    assert _manager.install("vdmc", **options) == first
    second = _manager.install("vdmc", reinstall=True, **options)
    assert second["ok"] and second["components"] != first["components"]
    assert not old_dir.exists()
    assert _manager.install("vdmc", **options) == second
    assert _manager.install("vdmc", reinstall=True, **options) == first


def test_explicit_vdmc_root_takes_precedence_over_registered_tools(tmp_path, monkeypatch):
    from open4d.codecs import vdmc as _o4d
    tool = tmp_path / "build/Release/bin/decode"
    tool.parent.mkdir(parents=True)
    tool.write_text("#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    monkeypatch.setenv("OPEN4D_VDMC_ROOT", str(tmp_path))
    monkeypatch.delenv("OPEN4D_VDMC_DECODER", raising=False)
    monkeypatch.setattr(_o4d, "managed_tool", lambda *a: pytest.fail("explicit root must win"))
    assert _o4d._executable(None, "vdmc", "decoder") == tool
