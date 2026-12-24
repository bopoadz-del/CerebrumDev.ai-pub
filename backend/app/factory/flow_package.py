"""What a finished build of the new engine hands to its user.

A run is handed over only when its record says ``store_green``. What goes into
the zip is the product: every file the approved plan lists, and everything else
the Writer built, less what is the Factory's or a tool's:

* the coder's own home and state, caches and environments
  (``flow.grader.WORKSPACE_DIRS``, the folders the Grader skips too);
* the Factory's record of the build, which stands in ``docs/``. A file under
  ``docs/`` ships only when the approved plan lists it as the product's own;
* what neither exporter has ever shipped (``builds_push.is_exported``).

The same files are saved to the builds repository (``save_to_builds``), on the
platform's own branch ``build/<platform_id>``: a finished product, and what was
built of one that was held or stopped, whose commit message says how it ended.
That repository can be read by
anyone, so nothing but the product goes, and a product that holds one of this
server's own secrets does not go at all.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

from app.factory.build.builds_push import _scrub, builds_token, is_exported, push_workspace
from app.factory.build.platform_branch import archive_branch, builds_remote
from app.factory.build.platform_identity import branch_of_record
from app.factory.flow import flow_run
from app.factory.flow.architect_order import load_order
from app.factory.flow.build_facts import PLAN_JSON_RELPATH, plan_files
from app.factory.flow.build_round import BUILD_STEP
from app.factory.flow.grader import WORKSPACE_DIRS

logger = logging.getLogger("cerebrumdev.factory.flow")

STORE_GREEN = "store_green"
RECORDS_DIR = "docs"
#: The zip's name when the product's name holds no letter or digit.
PLAIN_NAME = "platform"
#: Where the save, or why there was none, is written for the build screen.
SAVED_RELPATH = Path("docs") / "SAVED.json"
#: The server's settings whose value is a secret, by the word their name ends in.
_SECRET_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|DSN|DATABASE_URL)$")
#: A shorter value is an ordinary word as often as a secret.
_SECRET_MIN_CHARS = 16


class NotStoreGreen(RuntimeError):
    """The run has not passed the Store gate; ``str(err)`` is for the user."""


class SecretInProduct(RuntimeError):
    """A file of the product holds one of this server's own secrets; ``str(err)`` is the file."""


def require_store_green(workspace: Path) -> str:
    """The zip's file name, from the product's own name, for a store-green run;
    any other run is ``NotStoreGreen``."""
    record = flow_run.load_flow_run(workspace)
    if record["outcome"] != STORE_GREEN:
        raise NotStoreGreen("this build has not passed all its steps, so there is no finished platform to download")
    return _name(workspace)


def _name(workspace: Path) -> str:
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


def product_files(workspace: Path) -> List[Path]:
    """The product's files, as paths under the workspace, in path order."""
    root, goes = Path(workspace), ships(workspace)
    return [p.relative_to(root) for p in sorted(root.rglob("*")) if p.is_file() and goes(p.relative_to(root))]


def _refuse_secrets(workspace: Path, files: List[Path], env: Mapping[str, str]) -> None:
    secrets = [v.encode("utf-8") for k, v in env.items() if _SECRET_NAME.search(k) and len(v) >= _SECRET_MIN_CHARS]
    for rel in files:
        body = (Path(workspace) / rel).read_bytes()
        if any(secret in body for secret in secrets):
            raise SecretInProduct(rel.as_posix())


def _save(workspace: Path, platform_id: str, env: Mapping[str, str]) -> Dict[str, Any]:
    record = flow_run.load_flow_run(workspace)
    steps = [entry["step"] for entry in record["steps"]]
    if record["outcome"] != STORE_GREEN and BUILD_STEP not in steps:
        return {"saved": False, "why": "nothing was built yet"}
    name = _name(workspace)
    ended = "passed all its steps" if record["outcome"] == STORE_GREEN else f"not finished: {record['outcome']} after step {steps[-1]}"
    if not builds_token(env):
        return {"saved": False, "why": "no builds repository is set up on this server"}
    files = product_files(workspace)
    _refuse_secrets(workspace, files, env)
    with tempfile.TemporaryDirectory(prefix="flow-save-") as tmp:
        tree = Path(tmp) / name
        for rel in files:
            (tree / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(Path(workspace) / rel, tree / rel)
        # An earlier build of the platform is kept under its own archive tag,
        # so the branch holds this product and nothing left over from that one.
        archive_branch(builds_remote(env), platform_id)
        ref = push_workspace(
            tree, env=env, session_id="", branch=branch_of_record(platform_id), message=f"{name}: {ended}"
        )
    return {"saved": True, "url": f"{ref.repository_url}/tree/{ref.branch}", "sha": ref.seed_sha}


def save_to_builds(workspace: Path, platform_id: str, env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """Save what a run built to the builds repository and write what came of it
    to ``SAVED_RELPATH``. A save that fails never touches the build's own
    result, so no error leaves here. Only the error's class is written for the
    page; git's own words, without the repository's key, go to the server's log."""
    env = os.environ if env is None else env
    try:
        outcome = _save(Path(workspace), platform_id, env)
    except SecretInProduct as exc:
        outcome = {"saved": False, "why": f"{exc} holds a secret of the server"}
    except Exception as exc:  # noqa: BLE001 - see above
        # A timed-out git call prints its whole command, address and key in it.
        said = "" if isinstance(exc, subprocess.SubprocessError) else _scrub(str(exc), builds_token(env))
        logger.warning("a build was not saved to the builds repository: %s %s", type(exc).__name__, said[:2000])
        outcome = {"saved": False, "why": type(exc).__name__}
    (Path(workspace) / SAVED_RELPATH).parent.mkdir(parents=True, exist_ok=True)
    (Path(workspace) / SAVED_RELPATH).write_text(json.dumps(outcome, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return outcome
