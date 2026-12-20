"""Run with python -m unittest tools.test_release from the checkout."""

from __future__ import annotations

import os
import sys
import unittest
from unittest.mock import patch

from tools import release_context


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
            del os.environ["CONDA_PREFIX"]
            release_context.check_environment()

    def test_failed_tag_lookup_never_invokes_git_tag(self) -> None:
        with (
            patch("ionbus_utils.git_utils.auto_generate_tag") as generate,
            patch("tools.release_context.subprocess.run") as run,
        ):
            generate.return_value = "EnvironmentLocationNotFound"
            with self.assertRaisesRegex(SystemExit, "Invalid release"):
                release_context.create_tag()
            generate.side_effect = RuntimeError("No previous tag found")
            with self.assertRaisesRegex(RuntimeError, "No previous tag"):
                release_context.create_tag()
            run.assert_not_called()
