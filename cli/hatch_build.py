"""Hatchling build hook to bundle AXIOM host runners without duplicating source files."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

_RUNNER_FILES = (
    "_fs_guard.py",
    "snapshot.py",
    "sandbox_runner.py",
    "windows_connector.py",
    "windows_files.py",
    "windows_picker.ps1",
)


class BundleHostRunnersHook(BuildHookInterface):
    """Copies AXIOM's stdlib-decoupled host runners into both sdist and wheel."""

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        root = Path(self.root).resolve()
        repo_axiom_dir = root.parent / "src" / "axiom"
        sdist_bundled_dir = root / "bundled" / "axiom"

        if (repo_axiom_dir / "sandbox_runner.py").is_file():
            source_dir = repo_axiom_dir
        elif (sdist_bundled_dir / "sandbox_runner.py").is_file():
            source_dir = sdist_bundled_dir
        else:
            raise FileNotFoundError(
                f"Could not locate AXIOM host runner files in {repo_axiom_dir} or {sdist_bundled_dir}."
            )

        force_include = build_data.setdefault("force_include", {})
        if self.target_name == "sdist":
            for filename in _RUNNER_FILES:
                force_include[str(source_dir / filename)] = f"bundled/axiom/{filename}"
        elif self.target_name == "wheel":
            for filename in _RUNNER_FILES:
                force_include[str(source_dir / filename)] = f"axiom/{filename}"
            force_include[str(root / "src" / "axiom_cli" / "_runner_init.py")] = "axiom/__init__.py"
