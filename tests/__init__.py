"""Run the suite from a flat IonBus checkout or an installed package."""

from __future__ import annotations

import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
if root.name == "ionbus_fintech" and (root / "__init__.py").is_file():
    sys.path.insert(0, str(root.parent))
