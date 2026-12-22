"""What a finished build of the new engine hands to its user.

A run is handed over only when its record says ``store_green``. What goes into
the zip is the product: every file the approved plan lists, and everything else
the Writer built, less what is the Factory's or a tool's:

* the coder's own home and state, caches and environments
  (``flow.grader.WORKSPACE_DIRS``, the folders the Grader skips too);
* the Factory's record of the build, which stands in ``docs/``. A file under
  ``docs/`` ships only when the approved plan lists it as the product's own;
* what neither exporter has ever shipped (``builds_push.is_exported``).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

from app.factory.build.builds_push import is_exported
from app.factory.flow import flow_run
from app.factory.flow.architect_order import load_order
from app.factory.flow.build_facts import PLAN_JSON_RELPATH, plan_files
from app.factory.flow.grader import WORKSPACE_DIRS

STORE_GREEN = "store_green"
RECORDS_DIR = "docs"
#: The zip's name when the product's name holds no letter or digit.
PLAIN_NAME = "platform"


class NotStoreGreen(RuntimeError):
    """The run has not passed the Store gate; ``str(err)`` is for the user."""


def require_store_green(workspace: Path) -> str:
    """The zip's file name, from the product's own name, for a store-green run;
    any other run is ``NotStoreGreen``."""
    record = flow_run.load_flow_run(workspace)
    if record["outcome"] != STORE_GREEN:
        raise NotStoreGreen("this build has not passed all its steps, so there is no finished platform to download")
    words = re.sub(r"[^a-z0-9]+", "-", load_order(workspace).product_name.lower()).strip("-")
    return words or PLAIN_NAME


def ships(workspace: Path) -> Callable[[Path], bool]:
    """Which workspace-relative paths go into the zip."""
    listed, blocks = plan_files((Path(workspace) / PLAN_JSON_RELPATH).read_bytes())
    own = {Path(path).as_posix() for path in (*listed, *blocks)}

    def goes(rel: Path) -> bool:
        if rel.as_posix() in own:
            return True
        if WORKSPACE_DIRS.intersection(rel.parts) or rel.parts[0] == RECORDS_DIR:
            return False
        return is_exported(rel)

    return goes
