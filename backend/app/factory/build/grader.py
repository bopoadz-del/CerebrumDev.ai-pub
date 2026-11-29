"""The GRADER: the writer's tree is graded BEFORE the TESTER judges it.

The grader is never the thing it grades (The_Level #6). The deterministic
layers are the KERNEL's -- function grade, two-dataset check, hardwiring
scan, prompt-leak diff, UI walk: nothing in them shares the writer's
weights. The model layer (Layer 2) runs only under an INDEPENDENT grader
identity: its provider:model:version must differ from the writer's,
compared case- and whitespace-insensitively. When the only configured
model IS the writer's model, the layer is REFUSED and the refusal is
quoted in the record -- self-grading produces a score that means nothing
and looks exactly like one that does, which is worse than no score at all.

Verdicts, not rework. The grader issues a tier:

* CERTIFIED      -- every layer ran and is green;
* NOT_CERTIFIED  -- a verdict about the tree: failing items quoted, and
                    every layer that could not run is quoted too ("the
                    report says what it did not check" -- a question never
                    asked is an ERROR, never a FAIL);
* ERROR          -- the grader itself could not run (an outage is a
                    verdict about the run, never about the tree).

The grader never shares a budget with the TESTER: the runner proceeds on
CERTIFIED; NOT_CERTIFIED with writer-owned items hands them back to the
WRITER for the grader's own REWORK_BUDGET rounds; anything else ends the run
with the quoted verdict, recorded as the WRITER phase's terminal verdict so a
resume re-enters WRITER, never TESTER.

grade.json + GRADE.md land in the workspace whatever the outcome, so the
build carries its grade and the N3 certification gate reads a real record.

NO HARDWIRING. Capability ids, input schemas, UI plans and Layer-2
questions come from the blueprint; expected values come from the
kernel/Store via the writer-blind vault; the forbidden set derives from
the brief; per-item check ids derive from data. The vault and every
grader scratch path live OUTSIDE the product workspace (vault.write_vault
enforces this and raises VaultLeak on any attempt to put the vault inside
the writer's tree).
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlparse

from app.factory.build.authority import capability_route
from app.factory.build.deploy_time_settings import SNIPPET as _DEPLOY_TIME_SNIPPET

logger = logging.getLogger("cerebrumdev.factory.grader")

#: The gate name this verdict travels under in the ledger and on the Floor.
#: A mechanism name, never a domain literal.
GRADER_GATE = "grader"

#: Disable switch, shaped like FACTORY_INCREMENTAL_REWORK: any truthy value
#: keeps the grader on; 0/off/false/no turns it off. Default ON.
DISABLE_ENV = "FACTORY_GRADER"

#: The verdict tiers. NOT_CERTIFIED is a verdict about the tree; ERROR is a
#: verdict about the run; CERTIFIED is the only pass.
CERTIFIED = "CERTIFIED"
NOT_CERTIFIED = "NOT_CERTIFIED"
ERROR = "ERROR"

#: The dedicated grader-model config (deliberately separate from the
#: writer's coder config -- independence is chosen by configuration, never
#: assumed). All three must be present for Layer 2 to run.
GRADER_LLM_KEY_ENV = "CEREBRUM_GRADER_LLM_API_KEY"
GRADER_LLM_BASE_URL_ENV = "CEREBRUM_GRADER_LLM_BASE_URL"
GRADER_LLM_MODEL_ENV = "CEREBRUM_GRADER_LLM_MODEL"
GRADER_LLM_VERSION_ENV = "CEREBRUM_GRADER_LLM_VERSION"

#: Per-file and total caps on the rendered product Layer 2 may see, so one
#: huge generated file cannot crowd out the rest of the tree.
_FILE_CHARS = 4000
_TOTAL_CHARS = 60_000

#: How long the grader waits for a booted product to answer /health.
_BOOT_READY_TIMEOUT_S = 60.0

#: Structured fields whose VALUES the user supplies about themselves (who the
#: client is, which project). The field NAMES are schema, not domain literals.
#: The product's own identity (id, name, vertical) is not among them: the
#: Factory assigns or defaults it and stamps it into the tree (FG-4).
_STRUCTURED_FIELDS = ("client", "project")

#: Directory names that never belong in the rendered product (grader and
#: environment scaffolding, not product source).
_RENDER_EXCLUDED_DIRS = ("__pycache__", ".venv", "node_modules", ".git")

#: Non-Python files rendered from the product's ``app/`` and ``frontend/``
#: trees. ``.jsonl`` is not among them: the only JSON-lines files rendered
#: are the writer's source records (``formula_resolution.SOURCE_RECORD_RELS``),
#: admitted by exact path. Any other ``.jsonl`` is data, and a large data file
#: whose path names a capability would otherwise join that capability's lead
#: and push its handler out of the call.
_RENDER_TEXT_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".css", ".html", ".json", ".md")

#: Document-shaped tokens (a basename with a document extension) in the
#: brief. Exact-token membership against this closed vocabulary is a contract
#: check (the suffix IS the token), not a vocabulary scan over text.
_DOC_EXTENSIONS = frozenset({
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".csv", ".tsv", ".txt", ".png", ".jpg", ".jpeg",
})


def grader_enabled() -> bool:
    """The grader is ON unless the disable switch says otherwise."""
    val = os.environ.get(DISABLE_ENV, "").strip().lower()
    return val not in ("0", "off", "false", "no")


def _as_mapping(blueprint: Any) -> Dict[str, Any]:
    """The blueprint as a plain mapping, whatever the caller handed in: a
    dict stays itself, a model object is dumped by its own dumper (model_dump
    first, else __dict__). No field is named here -- the object declares its
    own shape."""
    if isinstance(blueprint, Mapping):
        return dict(blueprint)
    dump = getattr(blueprint, "model_dump", None)
    if callable(dump):
        try:
            return dict(dump())
        except TypeError:
            pass
    return dict(getattr(blueprint, "__dict__", {}) or {})


def _structured_literals(blueprint: Mapping[str, Any]) -> set:
    """The blueprint's structured client/project values, read off the schema
    fields -- nothing hand-listed. They count as brief data only where the
    user's own words say them (``derive_forbidden``)."""
    out = set()
    if not isinstance(blueprint, Mapping):
        blueprint = dict(getattr(blueprint, "__dict__", {}) or {})
    for key in _STRUCTURED_FIELDS:
        value = blueprint.get(key)
        if isinstance(value, str) and value.strip():
            out.add(value.strip())
    return out


def _brief_text(blueprint: Mapping[str, Any], compiled_brief: Any) -> str:
    """The brief text the forbidden set and Layer 2 derive from: the
    compiled brief's own string values verbatim (never a JSON re-encode,
    which would escape the quotes the forbidden set must read), else the
    blueprint's own narrative fields."""
    if isinstance(compiled_brief, Mapping):
        parts: List[str] = []
        for value in compiled_brief.values():
            if isinstance(value, str) and value.strip():
                parts.append(value)
            elif isinstance(value, (Mapping, list)):
                parts.append(json.dumps(value, sort_keys=True, default=str))
        if parts:
            return "\n".join(parts)
    if isinstance(compiled_brief, str) and compiled_brief.strip():
        return compiled_brief
    if isinstance(blueprint, Mapping):
        parts = []
        for key in ("description", "narrative", "notes", "summary"):
            value = blueprint.get(key)
            if isinstance(value, str) and value.strip():
                parts.append(value)
        for cap in blueprint.get("capabilities") or []:
            if isinstance(cap, Mapping) and isinstance(cap.get("description"), str):
                parts.append(cap["description"])
        for mod in blueprint.get("ui_modules") or []:
            if isinstance(mod, str):
                parts.append(mod)
        return "\n".join(parts)
    return ""


def shown_customer_brief(supplied: Any) -> str:
    """The brief Layer 2 is shown: the customer brief, verbatim, or empty.

    A blueprint and a compiled Factory contract are not substituted for it.
    """
    from app.factory.build.customer_brief import stage_quote

    return stage_quote(supplied) or ""


def _tokens(text: str) -> List[str]:
    """Whitespace tokens with trailing punctuation stripped -- the structural
    tokenization the derivations read; no vocabulary decides anything here."""
    return [t.strip(".,;:()[]{}\"'`") for t in (text or "").split()]


def _said(value: str, text: str) -> bool:
    """``value`` occurs in ``text`` as whole tokens, case-insensitively: the
    user's own words say it."""
    pattern = r"(?<![A-Za-z0-9_])" + re.escape(value) + r"(?![A-Za-z0-9_])"
    return re.search(pattern, text or "", flags=re.IGNORECASE) is not None


def _contract_ids(blueprint: Mapping[str, Any]) -> set:
    """Identifiers the product contract REQUIRES the writer to use: the
    product's own identity, every capability id and every declared
    input name. They are never brief literals, whoever first said them."""
    out = {str(blueprint.get(k) or "") for k in ("product_id", "product_name", "vertical", "name")}
    for cap in blueprint.get("capabilities") or []:
        if isinstance(cap, Mapping):
            out.add(str(cap.get("id") or ""))
            # The declared ActionSpec input names (the shape the vault reads).
            out.update(str(k) for k in (cap.get("input_schema") or {}))
    return {v for v in out if v}


def derive_forbidden(
    blueprint: Mapping[str, Any],
    brief_text: str,
    factory_text: str,
) -> FrozenSet[str]:
    """The hardwiring scan's forbidden set, by PROVENANCE (FG-4): what the
    user's intake and documents supplied as identities and values.

    ``brief_text`` is the user-supplied brief recorded at dispatch. A
    literal enters only from it: the client/project values it says, its
    document references, its quoted spans, and its multi-word identity
    tokens (``product_literals.is_identity_token``, the rule brief hygiene
    applies: a single word or a display name is vocabulary). Never capitalisation, never a bare number
    (value hardwiring is the two-dataset check's), never a value the
    Factory defaulted. A literal the Factory's own part of the dispatched
    prompt (``factory_text``) also carries is platform vocabulary, and an
    identifier the contract requires is never a brief literal.

    When ``brief_text`` is a ``customer_brief.v1`` record it is read as
    ``customer_brief.supplied_parts`` gives it: the ask and every value the
    customer put in any other field, never the record's field names and
    never the document types the Factory took from file suffixes."""
    from app.factory.build.customer_brief import supplied_parts
    from app.factory.build.product_literals import is_identity_token

    prose, whole = supplied_parts(brief_text or "")
    text = "\n".join([prose, *whole])
    out: set = {v for v in _structured_literals(blueprint) if _said(v, text)}
    for token in _tokens(text):
        # A folded-upload marker carries the file name after the protocol
        # token; the equality on the marker half is a contract check on the
        # platform's own schema, never a scan for domain vocabulary.
        marker, sep, rest = token.partition(":")
        if sep and marker == "document" and rest.strip():
            name = rest.strip()
        elif Path(token).suffix.lower() in _DOC_EXTENSIONS:
            name = token
        else:
            if is_identity_token(token):
                out.add(token)
            continue
        out.add(name)
        if is_identity_token(Path(name).stem):
            out.add(Path(name).stem)
    # Quoted spans are paired inside each part by itself, so an unmatched
    # quote in the ask (an inch mark) never shifts the pairing in a value,
    # nor one value's in the next. A value the customer gave whole is a
    # literal by itself, within the same length bounds as a quoted span.
    for part in (prose, *whole):
        out.update(re.findall(r'"([^"]{3,60})"', part))
    out.update(value for value in whole if 3 <= len(value) <= 60)
    contract = _contract_ids(blueprint)
    return frozenset(
        sorted(v for v in out if len(v) <= 80 and v not in contract and not _said(v, factory_text))
    )


def _factory_part(prompt_text: str, *spans: str) -> str:
    """The Factory's own text in the dispatched prompt: the prompt with the
    brief it carried cut out."""
    out = prompt_text or ""
    for span in spans:
        if span and span.strip():
            out = out.replace(span, "\n")
    return out


class RenderedProduct(str):
    """FG-6: the render Layer 2 is shown, as text, with the files it shows
    (relative path -> the text rendered for it) as a typed field, so what is
    in view is read from structure, never parsed back out of the text."""

    files: Dict[str, str]
    #: Files the grounding question must read that are in the tree but are
    #: not in this render: a writer's source record (the file its cited
    #: sources live in) that did not fit whole, or a file the writer wrote
    #: that the budget crowded out. A question that must read them cannot be
    #: judged from this render.
    withheld: Tuple[str, ...]

    def __new__(
        cls, text: str, files: Mapping[str, str], withheld: Sequence[str] = ()
    ) -> "RenderedProduct":
        obj = super().__new__(cls, text)
        obj.files = dict(files)
        obj.withheld = tuple(withheld)
        return obj


def render_product(workspace: Path | str, first: Sequence[str] = ()) -> RenderedProduct:
    """A bounded, deterministic render of the product source for Layer 2:
    sorted relative paths, per-file and total caps, scaffold directories
    excluded. Ordering and caps are structural -- no file is named.

    ``first`` are path stems (the capability under grade): files whose
    relative path contains one are rendered before the rest and are exempt
    from the per-file cap; the total cap still holds.

    FG-6: the budget goes by ownership. After the lead, the writer's own
    files (``runner.rework_seed_paths``, the one derivation of them) are
    rendered before the Factory's and vendored files, so the files Layer 2
    grades the writer on are never crowded out by files the writer did
    not write.

    The writer's source records (``formula_resolution.SOURCE_RECORD_RELS``,
    one source) are what the grounding question checks every number
    against, so a row past a cut would be a citation the grader was never
    shown. They never take room from what the writer wrote: they render
    after the lead and the writer's own files, exempt from the per-file cap,
    and only if each fits whole in what the total cap has left; one that
    does not is not shown at all and is listed in ``withheld``. So no record
    size changes which of the writer's files a render shows. A writer's own
    file the budget cannot hold is listed there too: the numbers in it are
    ones the grounding question was never shown."""
    from app.factory.build.formula_resolution import SOURCE_RECORD_RELS
    from app.factory.build.runner import rework_seed_paths

    root = Path(workspace)
    stems = [s for s in first if s]
    files = sorted(root.rglob("*"))
    lead = [p for p in files if any(s in p.relative_to(root).as_posix() for s in stems)]
    lead_set = set(lead)
    whole = [p for p in files if p not in lead_set and p.relative_to(root).as_posix() in SOURCE_RECORD_RELS]
    whole_set = set(whole)
    writers = set(rework_seed_paths(root))
    rest = [p for p in files if p not in lead_set and p not in whole_set]
    own = [p for p in rest if p.relative_to(root).as_posix() in writers]
    own_set = set(own)
    blocks: List[str] = []
    shown: Dict[str, str] = {}
    withheld: List[str] = []
    budget = _TOTAL_CHARS
    for py in [*lead, *own, *whole, *(p for p in rest if p not in own_set)]:
        # Non-files (directories) reach read_text and raise OSError, which
        # the except skips -- one exclusion path, no redundant guard.
        rel_parts = py.relative_to(root).parts
        if set(rel_parts) & set(_RENDER_EXCLUDED_DIRS):
            continue
        top = rel_parts[0] if len(rel_parts) > 1 else ""
        rel = py.relative_to(root).as_posix()
        if py.suffix != ".py" and rel not in SOURCE_RECORD_RELS and not (
            top in ("app", "frontend") and py.suffix in _RENDER_TEXT_SUFFIXES
        ):
            continue
        try:
            text = py.read_text("utf-8", "replace")
        except OSError:
            continue
        if py not in lead_set and py not in whole_set and len(text) > _FILE_CHARS:
            text = text[:_FILE_CHARS] + "\n# ... truncated by the grader\n"
        block = f"## file: {rel}\n{text}\n"
        if len(block) > budget:
            if py in whole_set or py in own_set:
                withheld.append(rel)
            continue
        budget -= len(block)
        blocks.append(block)
        shown[rel] = text
    return RenderedProduct("\n".join(blocks), shown, withheld)


def _free_port() -> int:
    """An OS-assigned free port for the scratch boot -- never a fixed one."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


#: FG-2: the grading boot, defined once. It boots the product the way it is
#: deployed (the declared entrypoint's steps, then its server), in the
#: test-context environment the function harness runs in (never a copy of
#: the Factory's own process), in a fresh scratch directory per boot, and it
#: is always stopped. A boot that fails keeps its status and output tail, so
#: the finding says why.
_BOOT_STOP_GRACE_S = 5.0
_BOOT_POLL_S = 0.5
_BOOT_TAIL_CHARS = 800
_HEALTH_BODY_BYTES = 16_384

#: One interpreter per boot: deploy-time settings stood in exactly as the
#: function harness does (deploy_time_settings, one source), then the
#: declared pre-serve steps in order -- the first that fails ends the boot
#: with its own code, as ``set -eu`` does in the entrypoint -- then the
#: server. ``sys.argv[1]`` is the JSON boot plan.
_BOOT_LAUNCHER = _DEPLOY_TIME_SNIPPET + r"""
import json, os, runpy, subprocess, sys
_plan = json.loads(sys.argv[1])
_stand_in_for_deploy_time_settings(os.getcwd())
for _step in _plan["pre"]:
    _rc = subprocess.call([sys.executable, *_step])
    if _rc:
        sys.stderr.write("boot step %r exited %s\n" % (" ".join(_step), _rc))
        sys.exit(_rc)
sys.argv = ["uvicorn", *_plan["serve"]]
runpy.run_module("uvicorn", run_name="__main__")
"""


def boot_plan(workspace: Path | str, port: int) -> Dict[str, Any]:
    """What the grading boot runs, read from the deploy entrypoint contract
    (data_lifecycle, one source): its pre-serve steps when the product
    declares that entrypoint, then its served app on a private port."""
    from app.factory.build import data_lifecycle

    declared = (Path(workspace) / data_lifecycle.ENTRYPOINT_PATH).is_file()
    return {
        "pre": [list(step) for step in data_lifecycle.PRE_SERVE_STEPS] if declared else [],
        "serve": [data_lifecycle.SERVE_TARGET, "--host", "127.0.0.1", "--port", str(port)],
    }


def boot_env(
    workspace: Path | str, storage: Path, port: int, source: Optional[Mapping[str, str]] = None
) -> Dict[str, str]:
    """The booted product's environment: the one probe environment
    (function_grader.probe_env, the same the function and two-dataset
    probes run in) plus the port. From the Factory's process it keeps only what an
    interpreter needs from the OS to start -- never its keys or settings.
    DATABASE_URL is left unset, so the product's db contract reads its own
    default (a database under STORAGE_PATH)."""
    from app.factory.build.product_grader.function_grader import probe_env

    env = probe_env(workspace, storage, source)
    env["PORT"] = str(port)
    return env


def _signal_boot(proc: subprocess.Popen, *, kill: bool) -> None:
    """Signal the boot's whole process group on POSIX (a pre-serve step is
    a child of the launcher), the process itself elsewhere."""
    if os.name == "posix":
        import signal

        try:
            os.killpg(proc.pid, signal.SIGKILL if kill else signal.SIGTERM)
        except OSError:
            pass
    elif proc.poll() is None:
        (proc.kill if kill else proc.terminate)()


class GradingBoot:
    """One grading boot: the process, its fresh scratch directory and its
    captured output. ``stop`` ends all three and is safe to repeat."""

    def __init__(self, proc: subprocess.Popen, scratch: Path, log: Any, log_path: Path) -> None:
        self.proc = proc
        self.scratch = scratch
        self._log = log
        self._log_path = log_path
        self.stopped = False

    def poll(self) -> Optional[int]:
        return self.proc.poll()

    def output_tail(self, chars: int = _BOOT_TAIL_CHARS) -> str:
        """The last ``chars`` of the boot's own output, on one line."""
        try:
            self._log.flush()
            data = self._log_path.read_bytes()
        except (OSError, ValueError):
            return ""
        text = data.decode("utf-8", "replace").strip()
        return " | ".join(line.strip() for line in text[-chars:].splitlines() if line.strip())

    def stop(self) -> None:
        if self.stopped:
            return
        self.stopped = True
        try:
            if self.proc.poll() is None:
                _signal_boot(self.proc, kill=False)
                try:
                    self.proc.wait(timeout=_BOOT_STOP_GRACE_S)
                except subprocess.TimeoutExpired:
                    _signal_boot(self.proc, kill=True)
                    self.proc.wait(timeout=_BOOT_STOP_GRACE_S)
            # A pre-serve step outliving its launcher dies with the group.
            _signal_boot(self.proc, kill=True)
        finally:
            try:
                self._log.close()
            except OSError:
                pass
            shutil.rmtree(self.scratch, ignore_errors=True)


def _health(base_url: str) -> Tuple[Optional[int], bytes]:
    """One /health read: (status, body) for any HTTP answer, (None, b"")
    when nothing answered."""
    import http.client
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(base_url + "/health", timeout=2.0) as resp:
            return int(resp.status), resp.read(_HEALTH_BODY_BYTES)
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(_HEALTH_BODY_BYTES)
        except OSError:
            body = b""
        return int(exc.code), body
    except (OSError, http.client.HTTPException):
        return None, b""


def failing_health_checks(body: bytes) -> List[str]:
    """The checks a /health body reports as not ok, read from its declared
    shape (``{"checks": [{"name", "ok", "detail"}]}``) -- no check is named
    here."""
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return []
    checks = data.get("checks") if isinstance(data, dict) else None
    out: List[str] = []
    for check in checks if isinstance(checks, list) else []:
        if not isinstance(check, dict) or check.get("ok") is True or not check.get("name"):
            continue
        detail = str(check.get("detail") or "").strip()
        out.append(f"{check['name']} ({detail[:120]})" if detail else str(check["name"]))
    return out


def boot_failure_reason(
    *, exit_code: Optional[int], health_status: Optional[int], health_body: bytes, tail: str, waited_s: float
) -> str:
    """Why a grading boot did not come up: the process's exit code (or the
    wait it outlasted), the last /health status and its failing checks, and
    the boot's own output tail."""
    head = (
        f"product boot exited with code {exit_code}"
        if exit_code is not None
        else f"product boot did not answer /health 200 within {waited_s:g}s"
    )
    parts = [head, "last /health: " + (str(health_status) if health_status is not None else "no answer")]
    failing = failing_health_checks(health_body)
    if failing:
        parts.append("failing checks: " + ", ".join(failing))
    parts.append("output tail: " + (tail or "(no output)"))
    return "; ".join(parts)


def _await_health(boot: GradingBoot, base_url: str, timeout_s: float) -> Optional[str]:
    """None once /health answers 200; otherwise the failure reason."""
    deadline = time.monotonic() + timeout_s
    status: Optional[int] = None
    body = b""
    while True:
        code = boot.poll()
        if code is not None:
            return boot_failure_reason(
                exit_code=code, health_status=status, health_body=body, tail=boot.output_tail(), waited_s=timeout_s
            )
        got, got_body = _health(base_url)
        if got == 200:
            return None
        if got is not None:
            status, body = got, got_body
        if time.monotonic() >= deadline:
            return boot_failure_reason(
                exit_code=None, health_status=status, health_body=body, tail=boot.output_tail(), waited_s=timeout_s
            )
        time.sleep(_BOOT_POLL_S)


def boot_product(
    workspace: Path | str,
    *,
    ready_timeout_s: float = _BOOT_READY_TIMEOUT_S,
    source_env: Optional[Mapping[str, str]] = None,
) -> Tuple[Optional[GradingBoot], str]:
    """Boot the product for grading and wait for /health 200. Returns
    (boot, base_url), and the caller stops the boot; or (None, reason), with
    the boot already stopped and its scratch removed. A product that will
    not boot is a real finding, recorded honestly by the caller -- never a
    skipped grade."""
    root = Path(workspace)
    port = _free_port()
    scratch = Path(tempfile.mkdtemp(prefix="grader-boot-"))
    storage = scratch / "store"
    storage.mkdir()
    log_path = scratch / "boot.log"
    log = open(log_path, "wb")  # noqa: SIM115 -- GradingBoot.stop closes it
    try:
        proc = subprocess.Popen(
            [sys.executable, "-c", _BOOT_LAUNCHER, json.dumps(boot_plan(root, port))],
            cwd=str(root),
            env=boot_env(root, storage, port, source_env),
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=os.name == "posix",
        )
    except OSError as exc:
        log.close()
        shutil.rmtree(scratch, ignore_errors=True)
        return None, f"product boot did not start: {type(exc).__name__}"
    boot = GradingBoot(proc, scratch, log, log_path)
    base_url = f"http://127.0.0.1:{port}"
    try:
        reason = _await_health(boot, base_url, ready_timeout_s)
    except BaseException:
        boot.stop()
        raise
    if reason is None:
        return boot, base_url
    boot.stop()
    return None, reason


# --- independence (The_Level #6: the grader is never the thing it grades) ---


def _provider_token(host: str) -> str:
    """The provider token from a host: the registrable-domain root label.
    ``api.deepseek.com`` -> ``deepseek``, ``openrouter.ai`` -> ``openrouter``.
    No provider list is consulted -- the token is structural."""
    labels = [part for part in (host or "").strip().split(".") if part]
    return (labels[-2] if len(labels) >= 2 else (labels[0] if labels else "")).strip().lower()


def _norm_identity(provider: str, model: str, version: str = "") -> str:
    """The identity triple, normalised for comparison: provider, model and
    version, case- and whitespace-insensitive (every part stripped) -- a
    check defeated by capitalisation is not a check (The_Level #6)."""
    return ":".join(str(part).strip() for part in (provider, model, version)).lower()


def _model_family(model_id: str) -> str:
    """The vendor family of a model id, structurally: the vendor prefix
    before the first ``/``, else the leading alphabetic run of the name.
    ``anthropic/claude-sonnet-4.5`` -> ``anthropic``; ``deepseek-v3`` ->
    ``deepseek``. No model list is consulted."""
    text = str(model_id or "").strip().lower()
    if "/" in text:
        return text.split("/", 1)[0].strip()
    run = []
    for ch in text:
        if ch.isalpha():
            run.append(ch)
        else:
            break
    return "".join(run)


def writer_identity(env: Optional[Mapping[str, str]] = None) -> str:
    """The writer's CONFIGURED identity: provider and model from the coder's
    own configuration (never spelled here); version is carried when the
    coder declares one. A declaration only -- the in-build independence
    check uses :func:`recorded_writer_identity`, the model that ran (WK-1)."""
    from app.factory import code_cli

    values = env if env is not None else os.environ
    provider = code_cli.factory_code_provider() or "deepseek"
    model = values.get(code_cli.DEEPSEEK_CODE_MODEL_ENV, "").strip() or code_cli.DEFAULT_DEEPSEEK_MODEL
    version = values.get("DEEPSEEK_CODE_VERSION", "").strip()
    return _norm_identity(provider, model, version)


def grader_llm_config(env: Optional[Mapping[str, str]] = None) -> Optional[Dict[str, str]]:
    """The dedicated grader-model config, or None when it is not complete.
    Independence is chosen by configuration, never assumed: an incomplete
    config is an unconfigured grader, not a fallback to the writer's key."""
    values = env if env is not None else os.environ
    key = values.get(GRADER_LLM_KEY_ENV, "").strip()
    base_url = values.get(GRADER_LLM_BASE_URL_ENV, "").strip()
    model = values.get(GRADER_LLM_MODEL_ENV, "").strip()
    if not (key and base_url and model):
        return None
    return {
        "api_key": key,
        "base_url": base_url,
        "model": model,
        "version": values.get(GRADER_LLM_VERSION_ENV, "").strip(),
    }


def independence_refusal(writer_id: str, grader_cfg: Optional[Mapping[str, str]]) -> Optional[str]:
    """Why Layer 2 may not run, or None. An unconfigured grader is refused;
    a grader whose identity equals the writer's is refused -- self-grading
    produces a score that means nothing and looks exactly like one that
    does. The refusal is quoted, never swallowed."""
    if grader_cfg is None:
        return (
            "layer 2 not graded: no independent grader configured "
            "(CEREBRUM_GRADER_LLM_*); the writer's model may not grade the writer's tree"
        )
    host = urlparse(grader_cfg["base_url"]).hostname or ""
    grader_id = _norm_identity(
        _provider_token(host), grader_cfg["model"], grader_cfg.get("version", "")
    )
    if grader_id == writer_id:
        return (
            f"layer 2 refused: grader identity {grader_id} equals the writer's identity -- "
            "the grader may never be the thing it grades"
        )
    # Family-level independence (F5): refuse when the grader's model VENDOR
    # equals the writer's, even when the provider:model:version triple differs
    # (e.g. OpenRouter serving deepseek-v3 against a deepseek writer).
    writer_model = writer_id.split(":")[1] if ":" in (writer_id or "") else ""
    writer_family = _model_family(writer_model)
    grader_family = _model_family(grader_cfg["model"])
    if grader_family and writer_family and grader_family == writer_family:
        return (
            f"layer 2 refused: grader model family {grader_family!r} equals the "
            "writer's model family -- the grader may never share the writer's "
            "model vendor"
        )
    return None


def recorded_writer_identity(writer_run: Optional[Mapping[str, Any]]) -> Optional[str]:
    """The identity of the writer that RAN, from the provider and model its
    run receipt reported and the build recorded (WK-1), or None when either
    is missing. Never the configured identity: a configured model is a
    declaration, and a CLI that ran its own default makes it false."""
    record = writer_run if isinstance(writer_run, Mapping) else {}
    provider = str(record.get("provider") or "").strip()
    model = str(record.get("model") or "").strip()
    if not (provider and model):
        return None
    return _norm_identity(provider, model)


def graded_writer_identity(writer_run: Optional[Mapping[str, Any]]) -> Tuple[str, Optional[str]]:
    """The writer identity Layer 2's independence check is run against, and
    the build note that goes with it. The model the run's receipt reported
    is used when the build recorded one (WK-1). A receipt that named no model
    keeps the pre-WK-1 rule: the declared identity (:func:`writer_identity`),
    with a note saying so -- never a refusal of every build."""
    recorded = recorded_writer_identity(writer_run)
    if recorded is not None:
        return recorded, None
    return writer_identity(), "writer model not reported by the run; declared identity used"


def graded_writer_refusal(
    writer_run: Optional[Mapping[str, Any]], grader_cfg: Optional[Mapping[str, str]]
) -> Optional[str]:
    """Why Layer 2 may not run against THIS build's writer, or None. An
    unconfigured grader is refused first; then the identity from
    :func:`graded_writer_identity` meets the independence rule."""
    if grader_cfg is None:
        return independence_refusal("", None)
    writer_id, _note = graded_writer_identity(writer_run)
    return independence_refusal(writer_id, grader_cfg)


def _grader_complete(messages: List[Dict[str, str]]) -> str:
    """Layer 2's completion call against the DEDICATED grader endpoint: one
    fresh call, returned as the raw content text run_layer2 parses. The
    grader's own system prompt travels in ``messages`` -- this helper adds
    nothing and knows nothing about the product."""
    import httpx

    cfg = grader_llm_config()
    if cfg is None:
        raise RuntimeError("no independent grader configured (CEREBRUM_GRADER_LLM_*)")
    url = f"{cfg['base_url'].rstrip('/')}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if cfg["api_key"]:
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    with httpx.Client(timeout=60.0) as client:
        resp = client.post(
            url,
            json={"model": cfg["model"], "messages": messages},
            headers=headers,
        )
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]


def _layer2_layer1_view(functions: Mapping[str, Any], ui: Mapping[str, Any]) -> Dict[str, Any]:
    """The Layer-1 view Layer 2 may see: the recorded grades, nothing else
    (LAYER2_INPUTS is enforced by layer2_messages anyway)."""
    return {"ok": functions.get("ok") is True and ui.get("ok") is True, "functions": functions, "ui": ui}


@dataclass(frozen=True)
class _UiNotRun:
    """The UI layer when it could not run at all: the honest not-run shape
    ``ui_grader.UiGrade`` reports when its dependencies are unavailable.
    Degenerate UiGrade: every property derives from the (empty) steps and
    the reason, so a reader sees WHY it is not a pass."""

    reason: str = ""
    steps: Tuple[Dict[str, Any], ...] = ()

    @property
    def ran(self) -> bool:
        return bool(self.steps)

    @property
    def errors(self) -> List[str]:
        return [self.reason] if self.reason else []

    @property
    def failing(self) -> List[str]:
        return [str(step.get("name") or "") for step in self.steps if not step.get("passed")] + list(
            self.errors
        )

    @property
    def ok(self) -> bool:
        return self.ran and not self.failing

    def to_dict(self) -> Dict[str, Any]:
        return {"ok": self.ok, "ran": self.ran, "failing": self.failing, "steps": list(self.steps)}


#: The fixed reason-class enum a NOT_CERTIFIED round carries per failing
#: item (option (b), Advisor 13:24Z). Every class is derived from what the
#: grade record already holds -- no new check runs to produce one.
REASON_CLASSES: FrozenSet[str] = frozenset({
    "missing_route",      # no gradeable handle, or a route step that does not answer
    "stub_handler",       # one result for two valid inputs, or an answer no single declared field moves
    "handler_error",      # the handle raised, exited, timed out or did not import
    "wrong_envelope",     # the honest-error step did not get an honest error back
    "wrong_computation",  # outputs differ but do not match the kernel's
    "hardwired_value",    # an input-specific branch, a baked literal or a prompt leak
    "failed_ui_step",     # any other UI step that did not pass
    "layer2_fail",        # a Layer-2 question left open
    "ungraded",           # a layer that did not run (the report says what it did not check)
})

#: UI step kind -> reason class; every other failing kind is failed_ui_step.
_UI_KIND_CLASS: Mapping[str, str] = {"route": "missing_route", "honest_error": "wrong_envelope"}


def _named_capability(text: str, capability_ids: List[str]) -> str:
    """The capability id a recorded item names -- the item IS the id, ends in
    ``/<id>`` (a route target) or quotes ``'<id>'`` (a Layer-2 question) --
    else ``-``. Only ids from the blueprint are ever returned."""
    for cid in capability_ids:
        if text == cid or text.endswith(("/" + cid, capability_route(cid))) or f"'{cid}'" in text:
            return cid
    return "-"


def reason_classes(grade: Mapping[str, Any], capability_ids: List[str]) -> List[Dict[str, str]]:
    """Per failing item of a grade record: ``{capability, class, layer}``.

    ``class`` is from REASON_CLASSES; ``capability`` is a blueprint capability
    id or ``-``; ``layer`` names the grade layer. Read only from the record
    (no new check), and never product text or the writer's prose -- the
    pilot's public timeline relays these as they are.
    """
    from app.factory.build.product_grader.function_grader import ONE_RESULT
    from app.factory.build.product_grader.ui_grader import NOT_RUN
    from app.factory.build.product_grader.two_dataset import (
        HARDWIRED_CONSTANT,
        WRONG_COMPUTATION,
    )

    cids = [str(c) for c in capability_ids]
    out: List[Dict[str, str]] = []

    def add(text: str, cls: str, layer: str) -> None:
        out.append({"capability": _named_capability(text, cids), "class": cls, "layer": layer})

    layer1 = grade.get("layer1") or {}
    graded = set()
    for fn in (layer1.get("functions") or {}).get("functions") or []:
        cid = str(fn.get("capability_id") or "")
        graded.add(cid)
        if fn.get("ok") is True:
            continue
        if fn.get("two_input_passed") is True or fn.get("detail") == ONE_RESULT:
            add(cid, "stub_handler", "function")
        else:
            add(cid, "handler_error", "function")
    # A function the grade did not run: the Factory owes it, so it is
    # ungraded, never a stub or an error.
    for fn in (layer1.get("functions") or {}).get("ungraded") or []:
        cid = str(fn.get("capability_id") or "")
        graded.add(cid)
        add(cid, "ungraded", "function")
    for cid in cids:
        if cid not in graded:
            add(cid, "missing_route", "function")

    ui = layer1.get("ui") or {}
    if ui.get("ran") is not True:
        add("", "ungraded", "ui")
    for step in ui.get("steps") or []:
        # A step that did not run (an earlier chain step failed) was not
        # observed: it is a gap in the grade, never a failure of its own.
        if step.get("status") == NOT_RUN:
            add(str(step.get("target") or ""), "ungraded", "ui")
        elif not step.get("passed"):
            add(str(step.get("target") or ""), _UI_KIND_CLASS.get(str(step.get("kind")), "failed_ui_step"), "ui")

    for finding in (grade.get("hardwiring") or {}).get("findings") or []:
        verdict = finding.get("verdict")
        cls = (
            "stub_handler" if verdict == HARDWIRED_CONSTANT
            else "wrong_computation" if verdict == WRONG_COMPUTATION
            else "hardwired_value"
        )
        add(str(finding.get("capability") or ""), cls, "hardwiring")

    from app.factory.build.product_grader.grade_record import open_fails, unasked

    layer2 = grade.get("layer2") or {}
    if layer2.get("ran") is not True:
        add("", "ungraded", "layer2")
    else:
        for question in open_fails(layer2):
            add(question, "layer2_fail", "layer2")
        for question in unasked(layer2):
            add(question, "ungraded", "layer2")
    return out


@dataclass(frozen=True)
class GraderVerdict:
    """The grader's verdict. ``tier`` is CERTIFIED / NOT_CERTIFIED / ERROR;
    ``items`` quotes every failing or refused item; ``ungraded`` quotes every
    layer that could not run (the report says what it did not check)."""

    tier: str
    items: Tuple[str, ...] = ()
    ungraded: Tuple[str, ...] = ()
    grade: Optional[Mapping[str, Any]] = None
    #: NOT_CERTIFIED only: the reason class per failing item (reason_classes).
    reasons: Tuple[Mapping[str, str], ...] = ()
    #: FG-1, owner by construction. ``writer_items``: the failing items the
    #: writer authored and can repair -- the ONLY rows a writer round is
    #: spent on. ``factory_owed``: findings in files the Factory wrote
    #: (stamped or vendored), recorded and never billed to the writer.
    #: ``items`` stays the full quoted list; run-level gaps (``ungraded``,
    #: a refusal) are in neither owner list.
    writer_items: Tuple[str, ...] = ()
    factory_owed: Tuple[str, ...] = ()
    #: Build notes that change no tier (e.g. which writer identity the
    #: independence check used).
    notes: Tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.tier == CERTIFIED


class _BriefOmitted:
    """``_grade_ui`` was not given a brief. Distinct from a brief that is
    missing: only an explicit brief is checked, so a caller that does not
    pass one is not blocked."""


_BRIEF_OMITTED = _BriefOmitted()


def _grade_ui(
    blueprint: Mapping[str, Any],
    root: Path,
    gradroot: Path,
    base_url: Optional[str],
    *,
    brief: Any = _BRIEF_OMITTED,
) -> Tuple[Any, bool, str]:
    """The UI layer, honestly: it runs when the product boots and the
    playwright toolchain exists; otherwise it is recorded as NOT RUN -- a
    quoted gap, never a fabricated green. A boot this layer starts is
    stopped on every exit path.

    An explicit brief that cannot be read stops the layer before a boot:
    nothing runs, and the result is the brief-unreadable block.
    """
    if brief is not _BRIEF_OMITTED:
        from app.factory.build.product_grader.ui_grader import BRIEF_UNREADABLE, _split_plan, _unreadable_block

        _run, _skip, block = _split_plan(blueprint if isinstance(blueprint, Mapping) else {}, brief)
        if block:
            return _unreadable_block(), False, BRIEF_UNREADABLE
    ui_not_run = ""
    boot: Optional[GradingBoot] = None
    try:
        if base_url is None:
            try:
                boot, booted = boot_product(root)
            except Exception as exc:  # noqa: BLE001 -- recorded below, not raised
                boot = None
                booted = ""
                ui_not_run = f"UI run did not happen: boot failed: {type(exc).__name__}"
            # boot_product returns (boot, url) on success and (None, reason)
            # on failure -- only a live boot's url is a base_url.
            if boot is None:
                if not ui_not_run:
                    ui_not_run = f"UI run did not happen: {booted or 'product did not boot'}"
                base_url = None
            else:
                base_url = booted
        try:
            from app.factory.build.product_grader import ui_grader
        except Exception as exc:  # noqa: BLE001 -- a missing optional dependency
            ui_grader = None
            ui_not_run = ui_not_run or f"UI run did not happen: {type(exc).__name__}: {exc}"
        if ui_grader is None:
            ui: Any = _UiNotRun(ui_not_run or "UI run did not happen: the UI grader is unavailable")
            return ui, False, ui_not_run
        if base_url:
            passed = {} if brief is _BRIEF_OMITTED else {"brief": brief}
            ui = ui_grader.grade_ui(blueprint, gradroot / "ui", base_url=base_url, **passed)
        else:
            ui = ui_grader.UiGrade(
                [], [ui_not_run or "UI run did not happen: no base URL for the rendered product"]
            )
        ui_ran = bool(ui.ran)
    finally:
        if boot is not None:
            boot.stop()
    if not ui_ran and not ui_not_run:
        ui_not_run = "; ".join(str(e) for e in ui.errors) or "UI run did not happen"
    return ui, ui_ran, ui_not_run


#: Ends a finding's locator and starts its evidence (``grader_findings``
#: reads the locator up to it).
EVIDENCE_SEP = " -- "


def _with_evidence(item: str, evidence: str) -> str:
    """``item`` followed by its evidence, or ``item`` alone when there is none."""
    return f"{item}{EVIDENCE_SEP}{evidence}" if evidence else item


def _fn_evidence(functions: Any, name: str) -> str:
    """The function grade's evidence for ``name``; empty when the grade
    offers none."""
    evidence = getattr(functions, "evidence", None)
    return str(evidence(name) or "") if callable(evidence) else ""


def run_grader(
    *,
    blueprint: Mapping[str, Any],
    workspace: Path | str,
    product_id: str,
    plan_capabilities: Sequence[str],
    state_specs: Optional[Mapping[str, Any]] = None,
    route_bodies: Optional[Mapping[str, Any]] = None,
    compiled_brief: Any = None,
    prompt_text: str = "",
    supplied_text: Optional[str] = None,
    store_root: Any = None,
    base_url: Optional[str] = None,
    python: str = sys.executable,
    grader_root: Optional[Path | str] = None,
    writer_run: Optional[Mapping[str, Any]] = None,
) -> GraderVerdict:
    """Grade the writer's tree and write the record into it. Returns the
    verdict; raises nothing (an outage is an ERROR verdict, never an
    exception the runner must guess about).

    ``plan_capabilities`` is the plan's capability list TESTER iterates;
    ``state_specs`` / ``route_bodies`` are the build state TESTER reads its
    spec from -- the function grade samples exactly what TESTER samples."""
    root = Path(workspace)
    blueprint = _as_mapping(blueprint)
    gradroot = Path(grader_root) if grader_root else root.parent / (root.name + ".grader")
    brief = _brief_text(blueprint, compiled_brief)
    # Layer 2 is shown the customer brief verbatim. A blueprint or a Factory
    # contract is not substituted when that brief is missing.
    shown_brief = shown_customer_brief(supplied_text)
    vertical = str(blueprint.get("vertical") or "")
    cids = [
        str(cap.get("id") or "")
        for cap in (blueprint.get("capabilities") or [])
        if isinstance(cap, Mapping) and cap.get("id")
    ]

    from app.factory.build.product_grader import (
        function_grader as fg,
        grade_record,
        grade_writer,
        layer2,
        scan_generated,
        two_dataset,
        vault,
    )
    from app.factory.build.product_grader.grade_md import render_md as render_grade_md

    # --- Layer 1 functions + the writer-blind vault -----------------------
    functions: Any = None
    outage: Optional[str] = None
    try:
        functions = fg.grade_functions(
            blueprint,
            root,
            capability_ids=plan_capabilities,
            state_specs=state_specs,
            route_bodies=route_bodies,
            python=python,
            grader_root=gradroot,
            store_root=store_root,
        )
    except Exception as exc:  # noqa: BLE001 -- an outage is named, never silent
        outage = f"function grade could not run: {type(exc).__name__}: {exc}"
        logger.exception("grader function grade failed")

    # --- two-dataset + hardwiring scan + prompt leak ----------------------
    hardwiring: Optional[Mapping[str, Any]] = None
    rendered = render_product(root)
    if functions is not None:
        resolve = fg._definition_resolver(vertical, store_root)
        schemas = fg._input_schemas(blueprint)
        # The A/B seeds derive from the SAME vault the function grade built
        # (writer-blind, kernel-computed) -- the deterministic checks own
        # nothing of their own, so they cannot exist without a function
        # grade to hang off.
        vault_record = functions.vault or {}
        seed_a = int(vault_record.get("seed") or vault.new_seed())
        pairs = two_dataset.build_datasets(cids, resolve, schemas, seed_a, seed_a + 1)
        checks = two_dataset.run_two_dataset(pairs, root, python=python)
        verdicts = {check.capability_id: check.verdict for check in checks}
        supplied = brief if supplied_text is None else supplied_text
        factory_text = _factory_part(prompt_text, brief, supplied)
        forbidden = derive_forbidden(blueprint, supplied, factory_text)
        hits = scan_generated.forbidden_hits(root, forbidden)
        leaks = scan_generated.prompt_leak(root, supplied, factory_text, prompt_text)
        # FG-1: who wrote each file is read from the provenance the Factory
        # records (the stamp registry and the build's own CLONER lock), the
        # same file_origin the Store gate bills its audit rows by.
        from app.factory.build.factory_receipt import file_receipt

        hardwiring = grade_record.hardwiring_section(
            verdicts, hits, leaks, origin=file_receipt(root).file_origin
        )

    # --- Layer 1 UI -------------------------------------------------------
    # Steps come from the customer's brief. Blueprint text does not stand in
    # for one, and the Factory contract on its own is not a brief. No
    # customer text blocks the UI grade: nothing further in this layer runs.
    from app.factory.build.product_grader import ui_grader as _ui_steps

    ui_brief = _ui_steps.brief_for_steps(
        blueprint, supplied=supplied_text, compiled=compiled_brief
    )
    ui, ui_ran, ui_not_run = _grade_ui(blueprint, root, gradroot, base_url, brief=ui_brief)
    brief_blocked = ui_not_run == _ui_steps.BRIEF_UNREADABLE
    # A function the grade did not run is a gap the Factory owes: quoted as
    # ungraded, not a FAIL.
    ungraded: List[str] = [
        f"function ungraded: {f.capability_id}: {f.detail}"
        for f in (functions.ungraded if functions is not None else [])
    ]

    # --- Layer 2, under an independent grader identity --------------------
    l2: Mapping[str, Any]
    if ui_not_run:
        ungraded.append(ui_not_run)
    refusal = graded_writer_refusal(writer_run, grader_llm_config())
    _writer_id, writer_note = graded_writer_identity(writer_run)
    notes = tuple(n for n in (writer_note,) if n)
    if brief_blocked:
        # The brief cannot be read. Do not ask Layer 2, and do not grade steps.
        l2 = {"ran": False, "verdicts": [], "open_fails": []}
    elif refusal:
        l2 = {"ran": False, "verdicts": [], "open_fails": [refusal]}
        ungraded.append(refusal)
    else:
        # A function grade that never ran is written as its honest RED shape,
        # so the record carries the outage instead of a missing layer.
        if functions is not None:
            fn_dict = functions.to_dict()
        else:
            fn_dict = {
                "ok": False,
                "graded": 0,
                "min_functions": None,
                "failing": [outage or "function grade did not run"],
                "functions": [],
            }
        ui_dict = ui.to_dict()
        layer1_view = _layer2_layer1_view(fn_dict, ui_dict)
        l2_inputs = {"compiled_brief": shown_brief, "rendered_product": rendered, "layer1": layer1_view}
        l2 = layer2.run_layer2(
            l2_inputs, blueprint, _grader_complete, render=lambda stems: render_product(root, first=stems)
        )
        # FG-6: a question the grader was not shown the files for is the
        # Factory's gap, quoted as ungraded -- never the writer's FAIL.
        ungraded.extend(grade_record.unasked(l2))

    # --- the record --------------------------------------------------------
    if functions is not None:
        fn_dict = functions.to_dict()
    else:
        fn_dict = {
            "ok": False,
            "graded": 0,
            "min_functions": None,
            "failing": [outage or "function grade did not run"],
            "functions": [],
        }
    grade = grade_record.build_grade(
        product_id=product_id,
        functions=fn_dict,
        ui=ui.to_dict(),
        layer2=l2,
        hardwiring=hardwiring,
    )
    try:
        grade_writer.write_grade_json(root, grade)
        (root / grade_writer.GRADE_MD).write_text(render_grade_md(grade), encoding="utf-8")
    except OSError as exc:  # noqa: BLE001 -- named, and the verdict still returns
        logger.exception("grader could not write the grade record")
        if outage is None:
            outage = f"grade record could not be written: {type(exc).__name__}: {exc}"

    # --- the verdict --------------------------------------------------------
    if brief_blocked and not outage:
        return GraderVerdict(
            tier=NOT_CERTIFIED,
            items=(_ui_steps.BRIEF_UNREADABLE,),
            ungraded=tuple(ungraded),
            grade=grade,
            notes=notes,
        )
    if outage:
        return GraderVerdict(tier=ERROR, items=(outage,), ungraded=tuple(ungraded), grade=grade, notes=notes)

    # Deterministic reds, computed once and quoted whatever the tier. Every
    # red is the writer's except a finding in a file the Factory wrote.
    items: List[str] = []
    factory_owed: List[str] = []
    fn_failing = list(functions.failing)
    # A failing function or screen step is handed on with what was checked
    # and what came back: a bare name tells the writer nothing to change.
    if not functions.ok:
        for name in fn_failing:
            items.append(_with_evidence(f"function grade FAIL: {name}", _fn_evidence(functions, name)))
    ui_failing = list(ui.failing) if ui_ran else []
    if ui_ran:
        rows = {str(r.get("name")): r for r in getattr(ui, "steps", None) or []}
        for name in ui_failing:
            evidence = _ui_steps.step_evidence(rows.get(name) or {})
            items.append(_with_evidence(f"UI step FAIL: {name}", evidence))
        # A step that did not run is a gap in the grade, not a finding about
        # the tree: it blocks certification and is not handed to the writer.
        for row in getattr(ui, "not_run", None) or []:
            ungraded.append(
                f"UI step not run: {row.get('name')} (blocked by {row.get('blocked_by')})"
            )
    if not refusal:
        # FG-5: what is open in Layer 2 is read from the record's one
        # derivation -- an answered FAIL is open and reaches the writer with
        # the grader's quoted evidence, so the tier cannot disagree with it.
        for row in grade_record.open_layer2(grade["layer2"]):
            items.append(grade_record.layer2_task(row))
    for finding in (hardwiring or {}).get("findings") or []:
        kind = finding.get("kind") if isinstance(finding, Mapping) else ""
        if kind == "function":
            cid = str(finding.get("capability") or "")
            items.append(f"de-hardwire {cid}: {finding.get('verdict')}")
        elif kind in ("forbidden_literal", "prompt_leak"):
            rel = str(finding.get("file") or "")
            what = "baked literals" if kind == "forbidden_literal" else "copied brief"
            if grade_record.finding_is_writers(finding):
                items.append(f"remove {what} from {rel}: {finding.get('literals')}")
            else:
                factory_owed.append(
                    f"FACTORY owes {what} in {rel} "
                    f"({finding.get('owner_reason')}): {finding.get('literals')}"
                )

    # A refused layer is a quoted NOT_CERTIFIED gap -- the report says what
    # it did not check, and no tier is issued over the gap.
    reasons = tuple(reason_classes(grade, cids))
    if refusal:
        return GraderVerdict(
            tier=NOT_CERTIFIED,
            items=(refusal,) + tuple(items) + tuple(factory_owed),
            ungraded=tuple(ungraded),
            grade=grade,
            reasons=reasons,
            writer_items=tuple(items),
            factory_owed=tuple(factory_owed),
            notes=notes,
        )

    # A Layer 2 that never answered is an outage -- a verdict about the run
    # (the grader could not grade), never about the tree.
    if l2.get("ran") is not True:
        return GraderVerdict(
            tier=ERROR,
            items=(f"Layer 2 did not run: {'; '.join(str(q) for q in l2.get('open_fails') or [])}",),
            ungraded=tuple(ungraded),
            grade=grade,
            notes=notes,
        )

    # A refused or unrun layer blocks certification: the report says what it
    # did not check, and no tier is issued over the gap.
    if ungraded or items or factory_owed:
        return GraderVerdict(
            tier=NOT_CERTIFIED,
            items=tuple(items) + tuple(factory_owed) + tuple(ungraded),
            ungraded=tuple(ungraded),
            grade=grade,
            reasons=reasons,
            writer_items=tuple(items),
            factory_owed=tuple(factory_owed),
            notes=notes,
        )
    return GraderVerdict(tier=CERTIFIED, grade=grade, notes=notes)
