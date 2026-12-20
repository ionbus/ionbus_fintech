"""Check the guide and linked resources in source or installed packages."""

from __future__ import annotations

import re
import unittest

from ionbus_utils.agent_skill import read_resource


class AgentGuideTests(unittest.TestCase):
    def test_packaged_guides(self) -> None:
        guide = read_resource("ionbus_fintech")
        links = re.findall(r"\]\((docs/[^)#]+\.md)\)", guide)
        self.assertEqual(
            set(links),
            {
                "docs/allocations.md",
                "docs/futures-rolls.md",
                "docs/instruments.md",
            },
        )
        for link in links:
            with self.subTest(link=link):
                self.assertTrue(read_resource("ionbus_fintech", link).strip())
