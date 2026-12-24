#!/usr/bin/env python3
"""Build the Windows agent release ZIP without the VM target lab."""

from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _ignore(_directory: str, names: list[str]) -> set[str]:
    return {
        name
        for name in names
        if name in {
            "__pycache__",
            ".pytest_cache",
            ".mypy_cache",
            ".ruff_cache",
            "storage.json",
        }
        or name.endswith((".pyc", ".pyo"))
    }


def _copy_tree(source: Path, target: Path) -> None:
    shutil.copytree(source, target, ignore=_ignore, dirs_exist_ok=True)


def _copy_file(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def _version_from_pyproject() -> str:
    for line in (ROOT / "pyproject.toml").read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("version") and "=" in line:
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit("could not read project version")


def _build_frontend() -> None:
    subprocess.run(["npm", "run", "build"], cwd=ROOT / "web", check=True)


def build_release(version: str, output_dir: Path, *, skip_build: bool = False) -> tuple[Path, Path]:
    if not skip_build:
        _build_frontend()
    if not (ROOT / "web" / "dist" / "index.html").is_file():
        raise SystemExit("web/dist/index.html is missing; run: cd web; npm run build")

    stage_root = Path(tempfile.mkdtemp(prefix="mini-cochise-release-"))
    stage = stage_root / f"mini-cochise-{version}"
    try:
        stage.mkdir(parents=True)
        _copy_tree(ROOT / "src", stage / "src")
        _copy_tree(ROOT / "tasks", stage / "tasks")
        _copy_tree(ROOT / "configs", stage / "configs")
        _copy_tree(ROOT / "docs", stage / "docs")
        _copy_file(ROOT / "pyproject.toml", stage / "pyproject.toml")
        _copy_file(ROOT / "uv.lock", stage / "uv.lock")
        _copy_file(ROOT / "docs" / "release" / "README.md", stage / "README.md")
        _copy_file(ROOT / "docs" / "release" / ".env.example", stage / ".env.example")
        # Course demo target fixture (local Acme static site for live demos).
        _copy_tree(ROOT / "demo", stage / "demo")

        # The release ships the attacker runtime, not the VM target lab.
        _copy_file(
            ROOT / "lab" / "attacker.compose.yml",
            stage / "lab" / "attacker.compose.yml",
        )
        _copy_file(
            ROOT / "lab" / "attacker" / "Dockerfile",
            stage / "lab" / "attacker" / "Dockerfile",
        )
        _copy_tree(
            ROOT / "lab" / "egress_proxy",
            stage / "lab" / "egress_proxy",
        )
        workspace = stage / "lab" / "attacker" / "workspace"
        workspace.mkdir(parents=True, exist_ok=True)
        _copy_file(
            ROOT / "lab" / "attacker" / "workspace" / ".gitkeep",
            workspace / ".gitkeep",
        )

        scripts = stage / "scripts"
        scripts.mkdir(parents=True, exist_ok=True)
        for name in (
            "common.ps1",
            "start.ps1",
            "start-agent.ps1",
            "check_env.ps1",
            "demo-target.ps1",
            "demo-target.py",
        ):
            _copy_file(ROOT / "scripts" / name, scripts / name)

        web = stage / "web"
        _copy_tree(ROOT / "web" / "src", web / "src")
        _copy_tree(ROOT / "web" / "dist", web / "dist")
        for name in (
            "package.json",
            "package-lock.json",
            "index.html",
            "vite.config.ts",
            "tsconfig.json",
            "README.md",
            "USAGE.md",
        ):
            source = ROOT / "web" / name
            if source.is_file():
                _copy_file(source, web / name)

        output_dir.mkdir(parents=True, exist_ok=True)
        archive = output_dir / f"mini-cochise-{version}-windows.zip"
        if archive.exists():
            archive.unlink()
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
            for path in sorted(stage.rglob("*")):
                if path.is_file():
                    bundle.write(path, path.relative_to(stage_root))

        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        checksums = output_dir / "SHA256SUMS.txt"
        checksums.write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
        return archive, checksums
    finally:
        shutil.rmtree(stage_root, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", default=_version_from_pyproject())
    parser.add_argument("--output-dir", default=str(ROOT / "release"))
    parser.add_argument("--skip-build", action="store_true")
    args = parser.parse_args()
    archive, checksums = build_release(
        args.version,
        Path(args.output_dir),
        skip_build=args.skip_build,
    )
    print(f"release: {archive}")
    print(f"size: {archive.stat().st_size} bytes")
    print(f"checksums: {checksums}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
