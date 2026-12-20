"""Windows staging must not confuse a local checkout with a distributable package."""
from pathlib import Path
import runpy
import subprocess

import pytest


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "packaging" / "windows" / "build.py"
    collect = runpy.run_path(str(script))["packaged_sources"]
    files = ["sodus/" + name + ".py" for name in
             ("__main__", "cli/__init__", "server", "onboarding", "workbench", "discovery", "factuality")]
    for name in [*files, "sodus/private.py", "sodus/debug.json"]:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "\0".join(files + ["sodus/debug.json", ""]).encode())
    return collect, files


def test_uses_tracked_python_only(bundle, tmp_path):
    collect, files = bundle
    assert collect(tmp_path) == files


@pytest.mark.parametrize("missing", ["workbench", "discovery"])
def test_local_but_untracked_entrypoint_stops_staging(bundle, tmp_path, missing):
    collect, files = bundle
    files.remove(f"sodus/{missing}.py")
    with pytest.raises(RuntimeError, match=missing):
        collect(tmp_path)
