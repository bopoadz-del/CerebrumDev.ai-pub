"""The certificate the Store gives a block it passed, for the Stores the tests make: the
Collector takes a Store block by its certificate (``store.not_taken``)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Sequence

from app.factory.flow import levels
from app.factory.flow.store import CERTIFICATE


def passed(level: str = "", limits: Sequence[str] = (), **more: Any) -> Dict[str, Any]:
    """A certificate that passed its block, at the top level unless one is named."""
    return {"verdict": "pass", "level": level or levels.level_ids()[-1], "limits": list(limits), **more}


def certify(folder: Path, **said: Any) -> Path:
    """Write ``passed(**said)`` as the block's certificate in its Store folder."""
    path = Path(folder) / CERTIFICATE
    path.write_text(json.dumps(passed(**said)), encoding="utf-8")
    return path
