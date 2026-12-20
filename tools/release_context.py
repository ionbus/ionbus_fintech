"""Validate the active Python environment and optionally tag a local release."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path


def check_environment() -> None:
    """Reject system Python and stale activation variables."""
    prefix = os.environ.get("VIRTUAL_ENV") or os.environ.get("CONDA_PREFIX")
    if not prefix or Path(prefix).resolve() != Path(sys.prefix).resolve():
        raise SystemExit(
            "ERROR: Activate a Pixi, Conda, or virtual environment first. "
            f"Python is running from {sys.executable}."
        )


def create_tag() -> None:
    """Use the version returned by ionbus_utils, never parsed log output."""
    from ionbus_utils.git_utils import auto_generate_tag

    tag = auto_generate_tag(".")
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+(?:rc[0-9]+)?", tag):
        raise SystemExit(f"ERROR: Invalid release version {tag!r}")
    subprocess.run(
        ["git", "tag", "-a", tag, "-m", f"auto-tag {tag}"], check=True
    )
    sys.stdout.write(f"Created local tag: {tag}\n")


if __name__ == "__main__":
    check_environment()
    if sys.argv[1:] == ["--tag"]:
        create_tag()
