"""Run with python -m unittest tools.test_release from the checkout."""

from __future__ import annotations

import os
import subprocess
import sys
import tarfile
import unittest
import zipfile
from contextlib import chdir
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tools import release_context


def fake_git(*, existing: str = "", observed: str = "1.2.3"):
    """Model tag state independently of the number of Git queries."""
    created = False

    def git(*args: str) -> str:
        nonlocal created
        if args == ("tag", "--points-at", "HEAD"):
            return observed if created else ""
        if args == ("tag", "--list", "1.2.3"):
            return existing
        if args == ("tag", "-a", "1.2.3", "-m", "auto-tag 1.2.3"):
            created = True
            return ""
        raise AssertionError(args)

    return git


class ReleaseTests(unittest.TestCase):
    def test_requires_active_environment(self) -> None:
        with patch.dict(os.environ, clear=True):
            with self.assertRaisesRegex(SystemExit, "Activate"):
                release_context.check_environment()
            os.environ["CONDA_PREFIX"] = os.path.join(sys.prefix, "stale")
            with self.assertRaisesRegex(SystemExit, "Activate"):
                release_context.check_environment()
            os.environ["CONDA_PREFIX"] = sys.prefix
            release_context.check_environment()
            os.environ["VIRTUAL_ENV"] = sys.prefix
            os.environ["CONDA_PREFIX"] = "stale"
            release_context.check_environment()

    def test_failed_tag_lookup_never_invokes_git_tag(self) -> None:
        with (
            patch("ionbus_utils.git_utils.auto_generate_tag") as generate,
            patch.object(release_context, "_git", return_value="") as git,
        ):
            generate.return_value = "EnvironmentLocationNotFound"
            with self.assertRaisesRegex(SystemExit, "Invalid release"):
                release_context.create_tag()
            generate.side_effect = RuntimeError("No previous tag found")
            with self.assertRaisesRegex(SystemExit, "No previous tag"):
                release_context.create_tag()
            for invocation in git.call_args_list:
                self.assertEqual(
                    invocation.args, ("tag", "--points-at", "HEAD")
                )

    def test_already_tagged_head(self) -> None:
        with (
            patch.object(release_context, "_git", return_value="0.1.0.0"),
            patch("ionbus_utils.git_utils.auto_generate_tag") as generate,
            self.assertRaisesRegex(SystemExit, "Omit --tag"),
        ):
            release_context.create_tag()
        generate.assert_not_called()

    def test_duplicate_version(self) -> None:
        with (
            patch.object(
                release_context,
                "_git",
                side_effect=fake_git(existing="1.2.3"),
            ),
            patch(
                "ionbus_utils.git_utils.auto_generate_tag",
                return_value="1.2.3",
            ),
            self.assertRaisesRegex(SystemExit, "already exists locally"),
        ):
            release_context.create_tag()

    def test_verify_created_tag(self) -> None:
        with patch(
            "ionbus_utils.git_utils.auto_generate_tag", return_value="1.2.3"
        ):
            for observed in ("", "1.2.4", "1.2.3\n1.2.4", "bad"):
                with (
                    self.subTest(observed=observed),
                    patch.object(
                        release_context,
                        "_git",
                        side_effect=fake_git(observed=observed),
                    ),
                    self.assertRaisesRegex(
                        SystemExit,
                        r"Local tag 1\.2\.3 was created.*git tag -d 1\.2\.3",
                    ),
                ):
                    release_context.create_tag()
            with patch.object(
                release_context, "_git", side_effect=fake_git()
            ) as git:
                self.assertEqual(release_context.create_tag(), "1.2.3")
                git.assert_any_call(
                    "tag", "-a", "1.2.3", "-m", "auto-tag 1.2.3"
                )

    def test_git_failure_shows_diagnostic(self) -> None:
        error = subprocess.CalledProcessError(1, "git", stderr="tag failed")
        with (
            patch("subprocess.check_output", side_effect=error),
            self.assertRaisesRegex(SystemExit, "tag failed"),
        ):
            release_context.current_tag()


class ArtifactTests(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        Path("dist").mkdir()
        self.wheel = Path("dist/ionbus_fintech-1.2.3-py3-none-any.whl")
        self.source = Path("dist/ionbus_fintech-1.2.3.tar.gz")
        self.legacy = Path("dist/ionbus-fintech-1.2.3.tar.gz")

    def write_archives(
        self, metadata="1.2.3", runtime="1.2.3", source="1.2.3"
    ) -> None:
        with zipfile.ZipFile(self.wheel, "w") as wheel:
            wheel.writestr("pkg.dist-info/METADATA", f"Version: {metadata}\n")
            wheel.writestr(
                "ionbus_fintech/_version.py", f'__version__ = "{runtime}"'
            )
        with tarfile.open(self.source, "w:gz") as archive:
            data = f"Version: {source}\n".encode()
            info = tarfile.TarInfo("pkg/PKG-INFO")
            info.size = len(data)
            archive.addfile(info, BytesIO(data))

    def test_legacy_and_ambiguous_sources(self) -> None:
        self.write_archives()
        self.source.rename(self.legacy)
        self.assertEqual(
            release_context.python_artifacts("1.2.3"),
            (self.wheel, self.legacy),
        )
        self.source.touch()
        with self.assertRaisesRegex(SystemExit, "found 2"):
            release_context.python_artifacts("1.2.3")

    def test_substring_is_not_a_version_match(self) -> None:
        self.write_archives()
        with self.assertRaisesRegex(SystemExit, "Missing release artifact"):
            release_context.python_artifacts("2.3")

    def test_mismatched_versions(self) -> None:
        for field in ("metadata", "runtime", "source"):
            with self.subTest(field=field):
                self.write_archives(**{field: "11.2.3"})
                with self.assertRaisesRegex(SystemExit, "does not match tag"):
                    release_context.verify_versions(
                        "1.2.3", self.wheel, self.source
                    )

    def test_upload_only_requested_version(self) -> None:
        self.write_archives()
        Path("dist/ionbus_fintech-11.2.3-py3-none-any.whl").touch()
        Path("dist/ionbus_fintech-11.2.3.tar.gz").touch()
        with (
            patch.object(release_context, "_git", return_value="1.2.3"),
            patch.object(release_context, "check_environment"),
            patch.object(
                sys, "argv", ["release_context.py", "--upload-pip", "1.2.3"]
            ),
            patch("subprocess.call", return_value=0) as upload,
            self.assertRaises(SystemExit) as result,
        ):
            release_context.main()
        self.assertEqual(result.exception.code, 0)
        upload.assert_called_once_with(
            [
                sys.executable,
                "-m",
                "twine",
                "upload",
                self.wheel,
                self.source,
            ]
        )
