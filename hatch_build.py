"""Hatch build hook that ensures the bundled SPA exists."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class FrontendBuildHook(BuildHookInterface):
    """Build the frontend before Hatch validates its forced inclusion."""

    def initialize(self, version: str, build_data: dict) -> None:
        frontend = Path(self.root) / "frontend"
        bun = shutil.which("bun")
        if bun is None:
            raise RuntimeError(
                "bun is required to build the meet web interface. "
                "Install it from https://bun.sh and run `uv run meet` again."
            )

        print("Building meet web interface...")
        subprocess.run(
            [bun, "install", "--frozen-lockfile"],
            cwd=frontend,
            check=True,
        )
        subprocess.run([bun, "run", "build"], cwd=frontend, check=True)


def get_build_hook() -> type[FrontendBuildHook]:
    return FrontendBuildHook
