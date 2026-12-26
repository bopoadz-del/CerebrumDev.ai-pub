"""What a finished build of the new engine hands to its user.

A finished platform is handed over only when its record says ``store_green``; of a
run that ended without it, its user can take a copy, marked not passed
(``require_ended``). What goes into
the zip is the product: every file the approved plan lists, and everything else
the Writer built, less what is the Factory's or a tool's:

* the coder's own home and state, caches and environments
  (``flow.grader.WORKSPACE_DIRS``, the folders the Grader skips too);
* the Factory's record of the build, which stands in ``docs/``. A file under
  ``docs/`` ships only when the approved plan lists it as the product's own;
* a folder that a tool installed packages into (``own_files.holds_packages``);
* what neither exporter has ever shipped (``builds_push.is_exported``);
* a link, and a file that has a second name somewhere: what it holds may lie
  outside the product (``own_files``). A product that has one is not handed
  over at all, so nothing is left out without a word.

The same files are saved to the builds repository (``save_to_builds``), on the
platform's own branch ``build/<platform_id>``: the branch is opened when the
build starts, and each pass of the Writer and the end of the run is one commit
on it, whose message says where the build stands. That repository can be read by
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
from urllib.parse import unquote
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from app.factory.build.branch_attach import checkpoint
from app.factory.build.builds_push import _scrub, builds_token, is_exported, push_workspace
from app.factory.build.platform_branch import archive_branch, branch_head, builds_remote
from app.factory.build.platform_identity import branch_of_record
from app.factory.flow import flow_run, pilot_label
from app.factory.flow.architect_order import load_order
from app.factory.flow.build_facts import PLAN_JSON_RELPATH, plan_files
from app.factory.flow.build_round import BUILD_STEP
from app.factory.flow.grader import FACTORY_RECORDS, RECORDS_DIR, WORKSPACE_DIRS
from app.factory.flow.own_files import holds_packages, is_its_own, make_way, not_its_own
from app.factory.flow_adapter import flow_build_in_flight, qa_root_for

logger = logging.getLogger("cerebrumdev.factory.flow")

STORE_GREEN = "store_green"
#: The zip's name when the product's name holds no letter or digit.
PLAIN_NAME = "platform"
#: Where the save, or why there was none, is written for the build screen: in the
#: QA root, where no Writer reaches it.
SAVED_FILE = "SAVED.json"
#: The server's settings whose value is a secret, by a word of their name.
_SECRET_NAME = re.compile(r"(^|_)((API)?KEY|TOKENS?|SECRETS?|PASS|PASSWD|PASSWORD|PWD|DSN|CREDENTIALS?|SALT|PRIVATE)(_|\d|$)|(DATABASE|REDIS|BROKER|WEBHOOK)_URL$", re.I)
#: A shorter value is an ordinary word as often as a secret.
_SECRET_MIN_CHARS = 8


class NotStoreGreen(RuntimeError):
    """The run has not passed the Store gate; ``str(err)`` is for the user."""


class NotItsOwnFile(NotStoreGreen):
    """The product holds a link or a file with a second name; ``str(err)`` is for the user."""


class SecretInProduct(RuntimeError):
    """A file of the product holds one of this server's own secrets; ``str(err)`` is the file."""


def require_store_green(workspace: Path) -> str:
    """The zip's file name, from the product's own name, for a store-green run;
    any other run is ``NotStoreGreen``."""
    record = flow_run.load_flow_run(workspace)
    if record["outcome"] != STORE_GREEN:
        raise NotStoreGreen("this build has not passed all its steps, so there is no finished platform to download")
    _refuse_links(workspace)
    return _name(workspace)


def require_ended(workspace: Path) -> Tuple[str, bytes]:
    """The zip's file name and its note, for the copy a user asks for of a build that ended
    without passing: what the Writer built, said to be not passed and where it stands. A build
    that still runs, or has built nothing yet, is ``NotStoreGreen``."""
    record = flow_run.load_flow_run(workspace)
    steps = [entry["step"] for entry in record["steps"]]
    if flow_build_in_flight(workspace) or BUILD_STEP not in steps:
        raise NotStoreGreen("this build is still running or has built nothing yet, so there is no copy to take")
    _refuse_links(workspace)
    _refuse_secrets(workspace, product_files(workspace), os.environ)
    note = (
        "# A COPY OF A BUILD THAT HAS NOT PASSED ALL ITS STEPS\n\n"
        f"Product: {load_order(workspace).product_name}\nBuild: {record['build_id']}\n"
        f"It stands at: {record['outcome']} after step {steps[-1]}\n\n"
        "It was taken because its owner asked for it. It carries no certificate.\n"
    )
    return f"{_name(workspace)}-not-passed", note.encode("utf-8")


def papers(workspace: Path) -> Dict[str, bytes]:
    """What goes into the zip of a finished platform beside its files: what it may be
    called, and what was not proven of it. A prototype has none."""
    order = load_order(workspace)
    said = pilot_label.label(flow_run.load_flow_run(workspace), order.level)
    return {pilot_label.PAPER: pilot_label.paper(order.product_name, said)} if said is not None else {}


def _refuse_links(workspace: Path) -> None:
    foreign = not_its_own(workspace, WORKSPACE_DIRS)
    if foreign:
        raise NotItsOwnFile("the product holds links, not files, so it cannot be handed over whole: " + ", ".join(foreign[:10]))


def _name(workspace: Path) -> str:
    words = re.sub(r"[^a-z0-9]+", "-", load_order(workspace).product_name.lower()).strip("-")
    return words or PLAIN_NAME


def ships(workspace: Path) -> Callable[[Path], bool]:
    """Which workspace-relative paths go into the zip."""
    listed, blocks = plan_files((Path(workspace) / PLAN_JSON_RELPATH).read_bytes())
    own = {Path(path).as_posix() for path in (*listed, *blocks)}
    root = Path(workspace).resolve()
    known: Dict[Path, bool] = {}

    def installed(folder: Path) -> bool:
        if folder not in known:
            known[folder] = holds_packages(root / folder)
        return known[folder]

    def goes(rel: Path) -> bool:
        if not is_its_own(root, rel) or (rel.parts[0] == RECORDS_DIR and len(rel.parts) == 2 and rel.name.lower() in FACTORY_RECORDS):
            return False
        if rel.as_posix() in own:
            return True
        if WORKSPACE_DIRS.intersection(rel.parts) or rel.parts[0] == RECORDS_DIR:
            return False
        if any(installed(folder) for folder in rel.parents if folder.parts):
            return False
        return is_exported(rel)

    return goes


def product_files(workspace: Path) -> List[Path]:
    """The product's files, as paths under the workspace, in path order."""
    root, goes = Path(workspace), ships(workspace)
    return [p.relative_to(root) for p in sorted(root.rglob("*")) if p.is_file() and goes(p.relative_to(root))]


def _refuse_secrets(workspace: Path, files: List[Path], env: Mapping[str, str]) -> None:
    named = {v for k, v in env.items() if _SECRET_NAME.search(k) and not v.startswith("sqlite")}
    secrets = [v.encode("utf-8") for v in named | {p for v in env.values() for p in _passwords_in(v)} if len(v) >= _SECRET_MIN_CHARS]
    for rel in files:
        body = rel.as_posix().encode("utf-8") + b"\n" + (Path(workspace) / rel).read_bytes()
        if any(secret in body for secret in secrets):
            # the name itself may be what holds it
            raise SecretInProduct("a file's name" if any(s in rel.as_posix().encode("utf-8") for s in secrets) else rel.as_posix())


def _passwords_in(value: str) -> List[str]:
    """What stands before the ``@`` of an address, whatever the setting that holds
    it is called: the password, and a name so long that it is a key itself."""
    if "://" not in value or "@" not in value:
        return []
    user, _, password = value.split("://", 1)[1].rsplit("@", 1)[0].partition(":")
    found = [password] if password else []
    found += [user] if len(user) >= 20 else []
    return found + [unquote(word) for word in found]


def _save(workspace: Path, platform_id: str, env: Mapping[str, str]) -> Dict[str, Any]:
    if not builds_token(env):
        return {"saved": False, "why": "no builds repository is set up on this server"}
    record = flow_run.load_flow_run(workspace)
    steps = [entry["step"] for entry in record["steps"]]
    name, files, stands = PLAIN_NAME, [], "the build has started"
    if record["outcome"] == STORE_GREEN or BUILD_STEP in steps:
        _refuse_links(workspace)
        name, files = _name(workspace), product_files(workspace)
        stands = "passed all its steps" if record["outcome"] == STORE_GREEN else f"not finished: {record['outcome']} after step {steps[-1]}"
        said = pilot_label.label(record, load_order(workspace).level)
        stands += f"\n\n{pilot_label.as_text(said)}" if said is not None else ""
    _refuse_secrets(workspace, files, env)
    with tempfile.TemporaryDirectory(prefix="flow-save-") as tmp:
        tree = Path(tmp) / name
        for rel in files:
            (tree / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(Path(workspace) / rel, tree / rel)  # with its mark that it can be run
        tree.mkdir(exist_ok=True)
        branch, message = branch_of_record(platform_id), f"{name}: {stands}"
        head, last = branch_head(builds_remote(env), platform_id), _last_saved(workspace)
        if head is not None and head == last.get("sha"):
            # This build's own branch, as it left it: one more commit on it, or none when there is nothing to add.
            return {**last, "sha": checkpoint(tree, branch, message=message, env=env, whole=True)} if files else last
        # Another build of the platform, or somebody's own work, is kept under its
        # archive tag, so the branch holds this product and nothing left over.
        archive_branch(builds_remote(env), platform_id)
        ref = push_workspace(tree, env=env, session_id="", branch=branch, message=message)
    return {"saved": True, "url": f"{ref.repository_url}/tree/{ref.branch}", "sha": ref.seed_sha}


def saved_path(workspace: Path) -> Path:
    return qa_root_for(workspace) / SAVED_FILE


def _last_saved(workspace: Path) -> Dict[str, Any]:
    """The save this build wrote last, or nothing."""
    try:
        last = json.loads(saved_path(workspace).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: last[k] for k in ("saved", "url", "sha") if k in last} if isinstance(last, dict) else {}


def save_to_builds(workspace: Path, platform_id: str, env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """Save what a run built to the builds repository and write what came of it
    to ``saved_path``. A save that fails never touches the build's own
    result, so no error leaves here. Only the error's class is written for the
    page; git's own words, without the repository's key, go to the server's log."""
    env = os.environ if env is None else env
    try:
        outcome = _save(Path(workspace), platform_id, env)
    except SecretInProduct as exc:
        outcome = {"saved": False, "why": f"{exc} holds a secret of the server"}
    except NotItsOwnFile as exc:
        outcome = {"saved": False, "why": str(exc)}
    except Exception as exc:  # noqa: BLE001 - see above
        # A timed-out git call prints its whole command, address and key in it.
        said = "" if isinstance(exc, subprocess.SubprocessError) else _scrub(str(exc), builds_token(env))
        logger.warning("a build was not saved to the builds repository: %s %s", type(exc).__name__, said[:2000])
        outcome = {**_last_saved(workspace), "saved": False, "why": type(exc).__name__}
    try:
        saved_path(workspace).parent.mkdir(parents=True, exist_ok=True)
        make_way(saved_path(workspace))
        saved_path(workspace).write_text(json.dumps(outcome, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except OSError as exc:
        logger.warning("where a build was saved could not be written down: %s", type(exc).__name__)
    return outcome
