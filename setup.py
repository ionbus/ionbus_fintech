"""Build ionbus-fintech from the repository root."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from setuptools import setup

VERSION_FILE = Path("_version.py")


def package_version() -> str:
    """Use the release tag, or the version bundled in a source archive."""
    tag = os.environ.get("GIT_DESCRIBE_TAG", "").strip()
    if os.environ.get("PKG_NAME") == "ionbus-fintech":
        # Conda's Git variables may describe an earlier commit.
        tag = os.environ["PKG_VERSION"]
    if not tag and Path(".git").exists():
        result = subprocess.run(
            ["git", "describe", "--tags", "--exact-match"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            tag = result.stdout.strip()
    if not tag and not Path(".git").exists() and VERSION_FILE.exists():
        match = re.search(
            r'__version__ = "([^"]+)"',
            VERSION_FILE.read_text(encoding="utf-8"),
        )
        if not match:
            raise ValueError("Missing version in source archive")
        return match[1]
    version = tag or "0.0.0"
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", version):
        raise ValueError(
            f"Expected a numeric IonBus release tag, got {version!r}"
        )
    VERSION_FILE.write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    return version


setup(
    # PEP 517 frontends can set argv[0] to their runner. Exclude this
    # build script from the modules discovered in the flat package.
    script_name="setup.py",
    version=package_version(),
    packages=["ionbus_fintech"],
    package_dir={"ionbus_fintech": "."},
    include_package_data=False,
    package_data={
        "ionbus_fintech": [
            "py.typed",
            "README.md",
            "README_AI.md",
            "RELEASING.md",
            "docs/allocations.md",
            "docs/futures-rolls.md",
            "docs/instruments.md",
            "docs/proposed_next_steps.md",
            "roll_instructions.csv",
        ],
    },
)
