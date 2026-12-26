"""An inspection of a product that is already built, asked for by the owner.

It goes the way of step 8 (``flow.inspection_round``), which runs the product in a copy.
The build's own folder, its record and its receipts are read and never written: what was
found lies beside the build, in ``<product folder>.trial``. It is how an inspection is
tried out before builds depend on it, and how a finished build is looked at again.

It costs money, so the caller says how much it may spend and what a million tokens of
each kind cost; before each question to the model the cost so far is worked out, and
none is asked once it is spent.
"""

from __future__ import annotations

import json
import logging
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

from app.factory.flow import architect_order, build_receipt, build_selftest, flow_run, inspection, inspection_round, qa_brief, qa_receipts, roles, runner
from app.factory.flow_adapter import flow_build_in_flight, flow_role_env, qa_root_for
from app.factory.blocks_source import resolve_blocks_root

logger = logging.getLogger("cerebrumdev.factory.flow")

STATE_FILE = "TRIAL.json"
INSTALL_TIMEOUT_S = 900.0
#: One inspection at a time: each runs two copies of a product and a browser.
_ONE = threading.Lock()


class TrialRefused(RuntimeError):
    """No inspection is started; ``str(err)`` is for the owner."""


class MoneySpent(RuntimeError):
    """What the owner allowed for it is spent."""


class Metered:
    """A model call that stops asking once ``limit_usd`` is spent. ``prices`` are dollars
    for a million tokens, by the names the provider counts them under; a kind of token
    that has no price costs what the dearest one does."""

    def __init__(self, call: Any, prices: Mapping[str, float], limit_usd: float) -> None:
        self.call, self.prices, self.limit_usd = call, dict(prices), limit_usd

    @property
    def used(self) -> Dict[str, Any]:
        return {**self.call.used, "usd": round(self.spent(), 4)}

    def spent(self) -> float:
        dearest = max(self.prices.values())
        counted = {name: count for name, count in self.call.used.items() if name != "calls" and not name.startswith("total")}
        return sum(count * self.prices.get(name, dearest) for name, count in counted.items()) / 1_000_000

    def __call__(self, messages: List[Dict[str, Any]]) -> Any:
        if self.spent() >= self.limit_usd:
            raise MoneySpent(f"the {self.limit_usd:g} dollars allowed for this inspection are spent")
        return self.call(messages)


def folder_of(product_root: Path) -> Path:
    return Path(str(product_root) + ".trial")


def _say(folder: Path, **facts: Any) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / STATE_FILE).write_text(json.dumps(facts, indent=2, default=str), encoding="utf-8")


def state(product_root: Path, *, whole: bool = False) -> Dict[str, Any]:
    """What is known of the inspection: how it stands, what it found and what it cost;
    ``whole`` gives every step it took as well."""
    folder = folder_of(product_root)
    if not (folder / STATE_FILE).is_file():
        return {"state": "none"}
    said = json.loads((folder / STATE_FILE).read_text(encoding="utf-8"))
    for name in (qa_receipts.INSPECTION_FILE, *(inspection.log_name(qa_receipts.INSPECTION_FILE, n) for n in (1, 2))):
        path = folder / "qa" / name
        if path.is_file():
            held = json.loads(path.read_text(encoding="utf-8"))
            said[name] = held if whole or name == qa_receipts.INSPECTION_FILE else {k: v for k, v in held.items() if k != "work"}
    return said


def _order_with_records(root: Path, folder: Path, env: Mapping[str, str]) -> architect_order.ArchitectOrder:
    """The build's order. One that was written before orders had rules for their records
    gets them: the Architect reads the same brief again, as he would for a build of today,
    and only those rules are taken from what he writes."""
    order = architect_order.load_order(root)
    if order.records:
        return order
    brief = json.loads((root / "docs" / "CHAT_BRIEF.json").read_text(encoding="utf-8"))
    store = resolve_blocks_root()
    if store is None:
        raise TrialRefused("the Store is not on this server")
    architect = roles.role_call("architect", env=env)
    again = folder / "order"
    runner.planned_step(runner.ARCHITECT_STEP, brief, workspace=again, store_root=store, architect_llm=architect, writer_llm=None)
    return order.model_copy(update={"records": architect_order.load_order(again).records})


def _run(root: Path, folder: Path, prices: Mapping[str, float], limit_usd: float) -> None:
    began, known = time.time(), {"limit_usd": limit_usd}
    qa = folder / "qa"
    try:
        shutil.copytree(qa_root_for(root), qa, symlinks=True)
        for name in qa_receipts.INSPECTION_FILES:
            for old in (name, *(inspection.log_name(name, attempt) for attempt in range(1, inspection_round.ATTEMPTS + 1))):
                (qa / old).unlink(missing_ok=True)
        env = flow_role_env()
        order = _order_with_records(root, folder, env)
        known["records"] = len(order.records)
        _say(folder, state="installing", began=began, **known)
        installed = build_selftest.install_requirements(root, INSTALL_TIMEOUT_S)
        if installed is not None and installed.exit_code != 0:
            raise TrialRefused("what the product needs did not install: " + installed.output_tail[-600:])
        _say(folder, state="inspecting", began=began, **known)
        call = roles.role_call("grader", env=env)
        call.conversation = True
        tester, _ = qa_receipts.load_receipts(qa)
        (look,) = inspection_round.inspectors(
            root, qa, order, build_receipt.load_receipt(root),
            fingerprint=qa_brief.load_qa_brief(qa).fingerprint, llms=[Metered(call, prices, limit_usd)], before=folder / "none",
        )
        said = look(tester, True)
        _say(folder, state="done", began=began, ended=time.time(), result=said.status, **known)
    except Exception as exc:  # noqa: BLE001 - it runs by itself: what went wrong is read from its state
        logger.warning("an inspection asked for by the owner broke off: %s: %s", type(exc).__name__, exc)
        _say(folder, state="failed", began=began, ended=time.time(), why=f"{type(exc).__name__}: {exc}"[:2000], **known)
    finally:
        if not flow_build_in_flight(root):  # a build that was started meanwhile has its own
            build_selftest.remove_packages(root)
        _ONE.release()


def start(product_root: Path, prices: Mapping[str, float], limit_usd: float, *, run: Optional[Callable[[Callable[[], None]], None]] = None) -> Path:
    """Start it in the background and return where it will write. One at a time, never on
    a build that is running, and only on one that was built and tested."""
    root = Path(product_root)
    if not prices or min(prices.values()) < 0 or max(prices.values()) <= 0 or limit_usd <= 0:
        raise TrialRefused("say what a million tokens of each kind cost and how much may be spent")
    if flow_build_in_flight(root):
        raise TrialRefused("this build is still running")
    if not (qa_root_for(root) / qa_receipts.GRADER_FILE).is_file() or build_receipt.load_receipt(root).status != build_receipt.BUILT:
        raise TrialRefused(f"this build was not built and tested: it stands at {flow_run.load_flow_run(root)['outcome']}")
    if not _ONE.acquire(blocking=False):
        raise TrialRefused("another inspection is going on")
    folder = folder_of(root)
    try:
        shutil.rmtree(folder, ignore_errors=True)
        _say(folder, state="copying", began=time.time(), limit_usd=limit_usd)
    except BaseException:
        _ONE.release()
        raise

    def work() -> None:
        _run(root, folder, prices, limit_usd)

    if run is not None:
        run(work)
    else:
        threading.Thread(target=work, name="inspection-trial", daemon=True).start()
    return folder
