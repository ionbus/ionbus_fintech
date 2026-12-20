"""Validate the release environment, local tag and Python artifacts."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tarfile
import zipfile
from email.parser import BytesHeaderParser
from importlib.util import find_spec
from pathlib import Path


def check_environment() -> None:
    """Reject system Python and stale activation variables."""
    prefix = os.environ.get("VIRTUAL_ENV") or os.environ.get("CONDA_PREFIX")
    if not prefix or Path(prefix).resolve() != Path(sys.prefix).resolve():
        raise SystemExit(
            "ERROR: Activate a Pixi, Conda, or virtual environment first. "
            f"Python is running from {sys.executable}."
        )


def _git(*args: str) -> str:
    try:
        return subprocess.check_output(
            ["git", *args], text=True, stderr=subprocess.PIPE
        ).strip()
    except subprocess.CalledProcessError as exc:
        raise SystemExit(f"ERROR: {exc.stderr.strip()}") from None


def _version(tag: str) -> str:
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+(?:rc[0-9]+)?", tag):
        raise SystemExit(f"ERROR: Invalid release version {tag!r}")
    return tag


def current_tag(expected: str | None = None) -> str:
    """Reject missing, ambiguous or unexpected tags before a release step."""
    tags = _git("tag", "--points-at", "HEAD").splitlines()
    if not tags:
        raise SystemExit(
            "ERROR: HEAD is not tagged. Use --tag to create one."
        )
    if len(tags) != 1:
        raise SystemExit(f"ERROR: Multiple tags on HEAD: {', '.join(tags)}")
    tag = _version(tags[0])
    if expected and tag != expected:
        raise SystemExit(f"ERROR: Expected HEAD tag {expected}, found {tag}")
    return tag


def create_tag() -> str:
    """Create a local tag and verify the exact version before returning."""
    from ionbus_utils.git_utils import auto_generate_tag

    if tags := _git("tag", "--points-at", "HEAD"):
        raise SystemExit(
            f"ERROR: HEAD already tagged ({', '.join(tags.splitlines())}). "
            "Omit --tag to use an existing release tag."
        )
    try:
        tag = _version(auto_generate_tag("."))
    except (RuntimeError, ValueError) as exc:
        raise SystemExit(
            f"ERROR: Cannot determine next version: {exc}"
        ) from None
    if _git("tag", "--list", tag):
        raise SystemExit(f"ERROR: Tag {tag} already exists locally.")
    _git("tag", "-a", tag, "-m", f"auto-tag {tag}")
    try:
        return current_tag(expected=tag)
    except SystemExit as exc:
        raise SystemExit(
            f"{exc}\nLocal tag {tag} was created. Inspect it before retrying. "
            f"To remove it, run git tag -d {tag}"
        ) from None


def python_artifacts(tag: str) -> tuple[Path, Path]:
    """Select only the two files produced by this package for this tag."""
    base = Path("dist") / f"ionbus_fintech-{_version(tag)}"
    wheel = Path(f"{base}-py3-none-any.whl")
    # Older setuptools releases preserved the hyphen in the sdist name.
    sources = [
        path
        for path in (
            Path(f"{base}.tar.gz"),
            Path(f"dist/ionbus-fintech-{tag}.tar.gz"),
        )
        if path.is_file()
    ]
    if not wheel.is_file():
        raise SystemExit(f"ERROR: Missing release artifact {wheel}")
    if len(sources) != 1:
        raise SystemExit(
            f"ERROR: Expected exactly one sdist for {tag}, found {len(sources)}"
        )
    return wheel, sources[0]


def _one_member(names: list[str], label: str) -> str:
    if len(names) != 1:
        raise SystemExit(f"ERROR: Expected one {label}, found {len(names)}")
    return names[0]


def verify_versions(tag: str, wheel: Path, source: Path) -> None:
    """Check the wheel runtime and both archives' metadata against the tag."""
    parser = BytesHeaderParser()
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        metadata = _one_member(
            [n for n in names if n.endswith(".dist-info/METADATA")],
            "wheel METADATA",
        )
        runtime = _one_member(
            [n for n in names if n == "ionbus_fintech/_version.py"],
            "wheel _version.py",
        )
        wheel_version = parser.parsebytes(archive.read(metadata))["Version"]
        match = re.search(
            r"""^__version__\s*=\s*(["'])([^"']+)\1""",
            archive.read(runtime).decode("utf-8"),
            re.MULTILINE,
        )
        runtime_version = match.group(2) if match else None

    with tarfile.open(source, "r:gz") as sdist:
        info = _one_member(
            [
                n
                for n in sdist.getnames()
                if n.count("/") == 1 and n.endswith("/PKG-INFO")
            ],
            "sdist PKG-INFO",
        )
        member = sdist.extractfile(info)
        if member is None:
            raise SystemExit(f"ERROR: Could not read {info}")
        source_version = parser.parsebytes(member.read())["Version"]

    for label, version in (
        ("wheel metadata", wheel_version),
        ("wheel runtime", runtime_version),
        ("sdist metadata", source_version),
    ):
        if version != tag:
            raise SystemExit(
                f"ERROR: {label} version {version!r} does not match tag {tag!r}"
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--tag", action="store_true")
    action.add_argument("--current-tag", action="store_true")
    action.add_argument("--check-pip", metavar="VERSION")
    action.add_argument("--upload-pip", metavar="VERSION")
    args = parser.parse_args()
    check_environment()
    if args.tag:
        sys.stdout.write(f"Created local tag: {create_tag()}\n")
    elif args.current_tag:
        sys.stdout.write(current_tag() + "\n")
    elif args.check_pip or args.upload_pip:
        tag = current_tag(expected=args.check_pip or args.upload_pip)
        paths = python_artifacts(tag)
        verify_versions(tag, *paths)
        if args.check_pip and find_spec("twine") is None:
            sys.stderr.write(
                "WARNING: twine is unavailable, skipping twine check\n"
            )
            return
        command = "check" if args.check_pip else "upload"
        raise SystemExit(
            subprocess.call([sys.executable, "-m", "twine", command, *paths])
        )


if __name__ == "__main__":
    main()
