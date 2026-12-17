"""Build the Windows installer from tracked source and hash-locked, redistributable inputs."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import urllib.request
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PYTHON = "https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip"
PYTHON_SHA = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"


def stage(target: Path) -> str:
    version = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]
    runtime = target / "runtime"
    runtime.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as d:
        archive = Path(d) / "python.zip"
        with urllib.request.urlopen(PYTHON, timeout=60) as response, archive.open("wb") as out:
            shutil.copyfileobj(response, out)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != PYTHON_SHA:
            raise RuntimeError("Python runtime SHA256 mismatch")
        with zipfile.ZipFile(archive) as z:
            z.extractall(runtime)
    subprocess.run([sys.executable, "-I", "-m", "pip", "--isolated", "install",
                    "--disable-pip-version-check", "--only-binary=:all:", "--no-deps",
                    "--no-compile", "--require-hashes", "--target", str(runtime),
                    "--python-version", "3.13", "--implementation", "cp", "--abi", "cp313",
                    "--platform", "win_amd64", "-r", str(HERE / "runtime.txt")], check=True)
    files = subprocess.check_output(["git", "ls-files", "-z", "--", "sodus"], cwd=ROOT).decode().split("\0")
    for rel in files:
        if rel.endswith(".py"):
            dest = runtime / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, dest)
    shutil.copyfile(ROOT / "openapi.yaml", runtime / "openapi.yaml")
    for folder, source, assets in (
        ("web", ROOT/"web", ["index.html","app.js","app.css"]),
        ("web/icons", ROOT/"web/icons", ["codex.svg","claude.svg","dsh.svg","opencode.svg","pi.svg","agy.svg","NOTICE.txt"]),
        ("branding", ROOT/"docs/branding/sodus", ["sodus-mark.svg","sodus-mark-reverse.svg","sodus-favicon.ico"]),
    ):
        destination = runtime / "share" / "sodus" / folder
        destination.mkdir(parents=True)
        for asset in assets:
            shutil.copyfile(source / asset, destination / asset)
    for name in ("sodus.cmd", "sodus-shell.cmd"):
        shutil.copyfile(HERE / name, target / name)
    subprocess.run([runtime / "python.exe", "-c",
                    "import sodus,yaml,zstandard,sqlite3; from sodus.server import SPEC_PATH; "
                    f"assert sodus.__version__ == {version!r} == yaml.safe_load(SPEC_PATH.read_text('utf8'))['info']['version']"],
                   check=True, cwd=target)
    return version


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--iscc", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        content = Path(tmp) / "app"
        version = stage(content)
        subprocess.run([args.iscc, "/Qp", f"/DPayload={content}", f"/DVersion={version}",
                        f"/O{out}", HERE / "setup.iss"], check=True)
    asset = out / f"Sodus-{version}-windows-x64-setup.exe"
    digest = hashlib.sha256(asset.read_bytes()).hexdigest()
    asset.with_suffix(".exe.sha256").write_text(f"{digest}  {asset.name}\n", encoding="ascii")


if __name__ == "__main__":
    main()
