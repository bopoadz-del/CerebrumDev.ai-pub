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

import ast
import copy
import json
import logging
import os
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

#: How long the grader waits for a booted product to answer /health.
_BOOT_READY_TIMEOUT_S = 60.0

#: Directory names that never belong in the rendered product (grader and
#: environment scaffolding, not product source).
_RENDER_EXCLUDED_DIRS = ("__pycache__", ".venv", "node_modules", ".git")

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


def shown_customer_brief(supplied: Any) -> str:
    """The brief Layer 2 is shown: the customer brief, verbatim, or empty.

    A blueprint and a compiled Factory contract are not substituted for it.
    """
    from app.factory.build.customer_brief import stage_quote

    return stage_quote(supplied) or ""


class RenderedProduct(str):
    """FG-6: the render Layer 2 is shown, as text, with the files it shows
    (relative path -> the text rendered for it) as a typed field, so what is
    in view is read from structure, never parsed back out of the text."""

    files: Dict[str, str]
    #: Files the question is about that this render does not show (path ->
    #: why): they could not be read.
    withheld: Dict[str, str]

    def __new__(
        cls, text: str, files: Mapping[str, str], withheld: Mapping[str, str] | None = None
    ) -> "RenderedProduct":
        obj = super().__new__(cls, text)
        obj.files = dict(files)
        obj.withheld = dict(withheld or {})
        return obj


#: A function carrying one of these decorators registers a route: the
#: decorator's path and the function it decorates are the product's own
#: routing table, stated by the product itself. (The HTTP method verbs are
#: protocol vocabulary, not a product's words.)
_ROUTE_METHODS = frozenset(
    {"get", "post", "put", "delete", "patch", "head", "options", "websocket", "route", "api_route"}
)


def _route_paths(fn: Any) -> List[str]:
    """The route paths ``fn`` registers (empty: it registers no route)."""
    paths: List[str] = []
    for dec in fn.decorator_list:
        if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) and dec.func.attr in _ROUTE_METHODS:
            paths += [a.value for a in dec.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
    return paths


def _import_targets(node: Any, py_files: FrozenSet[str]) -> List[Tuple[str, str]]:
    """(bound name, product file) for each product module an import binds.

    ``from app.actions import x`` binds ``x`` to ``app/actions/x.py`` when
    that file exists, else to the module's own file; only files that exist
    in the tree are returned, so nothing outside the product joins."""
    out: List[Tuple[str, str]] = []

    def dotted(name: str) -> List[str]:
        base = name.replace(".", "/")
        return [rel for rel in (f"{base}.py", f"{base}/__init__.py") if rel in py_files]

    if isinstance(node, ast.Import):
        for alias in node.names:
            out += [(alias.asname or alias.name.split(".")[0], rel) for rel in dotted(alias.name)]
    elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
        for alias in node.names:
            subs = dotted(f"{node.module}.{alias.name}")
            out += [(alias.asname or alias.name, rel) for rel in (subs or dotted(node.module))]
    return out


def _walk_all(nodes: Sequence[Any]):
    for node in nodes:
        for inner in ast.walk(node):
            yield inner


def route_reachable_files(workspace: Path | str, names: Sequence[str]) -> FrozenSet[str]:
    """The files a named capability or screen is judged on, followed from
    the product's OWN routing -- never a path-name match.

    For each route registration (a function with a route decorator) whose
    registration mentions one of ``names`` -- in its route path, or in the
    handler's own code or the code of the module-level functions the
    handler calls (one hop: the routing table states handler -> helpers) --
    the view holds the registering file plus every product module the
    handler's reach imports: imports written inside the reached functions,
    and module-level imports whose bound name the reach actually uses.
    A name no registration declares yields no files: the question is then
    not answerable (``layer2.unanswerable``), which is the Factory's debt,
    never a guess from how a path is spelled."""
    root = Path(workspace)
    trees: Dict[str, Any] = {}
    for py in sorted(root.rglob("*.py")):
        rel_parts = py.relative_to(root).parts
        if set(rel_parts) & set(_RENDER_EXCLUDED_DIRS):
            continue
        try:
            trees[py.relative_to(root).as_posix()] = ast.parse(py.read_text("utf-8", "strict"))
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
            continue
    py_files = frozenset(trees)
    wanted = [n for n in names if n]
    out: set = set()
    for rel, tree in trees.items():
        module_funcs = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        module_imports = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
        for fn in module_funcs.values():
            if not _route_paths(fn):
                continue
            called = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
            scope = [fn] + [g for name, g in module_funcs.items() if name in called and g is not fn]
            def _mentions(name: str) -> bool:
                for node in _walk_all(scope):
                    if isinstance(node, ast.Constant) and isinstance(node.value, str):
                        if name in node.value.replace("-", "_"):
                            return True
                    elif isinstance(node, ast.Name) and name in node.id:
                        return True
                    elif isinstance(node, ast.Attribute) and name in node.attr:
                        return True
                    elif isinstance(node, (ast.Import, ast.ImportFrom)):
                        dotted = [a.name for a in node.names]
                        if getattr(node, "module", None):
                            dotted.append(node.module)
                        if any(name in d.replace(".", "_") for d in dotted if d):
                            return True
                return False
            if not any(_mentions(name) for name in wanted):
                continue
            out.add(rel)
            used = {node.id for node in _walk_all(scope) if isinstance(node, ast.Name)}
            for node in _walk_all(scope):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    out.update(rel2 for _bound, rel2 in _import_targets(node, py_files))
            for node in module_imports:
                targets = _import_targets(node, py_files)
                if any(bound in used for bound, _rel in targets):
                    out.update(rel2 for _bound, rel2 in targets)
    return frozenset(out)


def render_product(workspace: Path | str, first: Sequence[str] = (), via_routes: bool = False) -> RenderedProduct:
    """The files one Layer 2 question is about, each shown whole, sorted by
    relative path, scaffold directories excluded. No file is cut and no
    other file joins them, so no count of characters decides what the
    grading model sees.

    ``first`` are the names of the capability or screen under grade. With
    ``via_routes`` (a capability) the files are the product's own routing's
    (:func:`route_reachable_files`): the route registrations that declare
    the name and the modules those handlers reach, one hop -- never a
    path-name match, so wiring that lives in a differently-named file is
    judged on its real files. Without it (a screen, whose module file name
    the ui_surface gate declares) the files are those whose relative path
    carries the name. With no name (the grounding question, which is about
    the writer's sources as a whole) they are the writer's own files
    (``runner.rework_seed_paths``, the one derivation of them) and the
    writer's source record (``formula_resolution.WRITER_DEFINITIONS_REL``).

    Every file is read strictly, so no character of a number is replaced.
    One that cannot be read is listed in ``withheld`` with why, and the
    question is not asked (``layer2.unanswerable``)."""
    from app.factory.build.formula_resolution import WRITER_DEFINITIONS_REL
    from app.factory.build.runner import rework_seed_paths

    root = Path(workspace)
    stems = [s for s in first if s]
    routed = route_reachable_files(root, stems) if (stems and via_routes) else None
    sources = set() if stems else {*rework_seed_paths(root), WRITER_DEFINITIONS_REL}
    blocks: List[str] = []
    shown: Dict[str, str] = {}
    withheld: Dict[str, str] = {}
    for py in sorted(root.rglob("*")):
        rel_parts = py.relative_to(root).parts
        if set(rel_parts) & set(_RENDER_EXCLUDED_DIRS):
            continue
        top = rel_parts[0] if len(rel_parts) > 1 else ""
        rel = py.relative_to(root).as_posix()
        if routed is not None:
            if rel not in routed:
                continue
        elif not (any(s in rel for s in stems) if stems else rel in sources):
            continue
        if py.suffix != ".py" and rel != WRITER_DEFINITIONS_REL and not (
            top in ("app", "frontend") and py.suffix in (".ts", ".tsx", ".js", ".jsx", ".css", ".html", ".json", ".md")
        ):
            continue
        if py.is_dir():
            # A directory is not a file the question is about, unless it
            # sits where one of the writer's sources should be.
            if rel in sources:
                withheld[rel] = "cannot be read: IsADirectoryError"
            continue
        try:
            text = py.read_text("utf-8", "strict")
        except (OSError, UnicodeDecodeError) as exc:
            withheld[rel] = f"cannot be read: {type(exc).__name__}"
            continue
        blocks.append(f"## file: {rel}\n{text}\n")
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
    "hardwired_value",    # an input-specific branch, or any other run verdict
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
    #: spent on. ``items`` stays the full quoted list; run-level gaps
    #: (``ungraded``, a refusal) are not writer items.
    writer_items: Tuple[str, ...] = ()
    #: Stable identities parallel to ``writer_items``, derived from the grade
    #: record rather than its changeable evidence.
    writer_keys: Tuple[str, ...] = ()
    #: Build notes that change no tier (e.g. which writer identity the
    #: independence check used).
    notes: Tuple[str, ...] = ()
    #: The port the UI layer graded on this round (``UiGrade.port``). The
    #: grading boot takes a fresh one each round, so the runner compares two
    #: rounds' findings with it masked (``runner.failure_key``). None when
    #: the UI layer graded no address.
    port: Optional[int] = None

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


def _writer_finding_key(layer: str, identity: Any) -> str:
    """A finding's stable identity, separate from its quoted evidence."""
    return json.dumps([layer, str(identity)], ensure_ascii=False, separators=(",", ":"))


def _without_overturned(grade: Mapping[str, Any], keys: Sequence[str]) -> Mapping[str, Any]:
    """Remove findings the fleet manager ruled false, retaining their raw rows."""
    dropped = {str(k) for k in keys}
    if not dropped:
        return grade
    from app.factory.build.product_grader import grade_record

    out = copy.deepcopy(dict(grade))
    functions = (out.get("layer1") or {}).get("functions") or {}
    functions["failing"] = [
        name for name in functions.get("failing") or []
        if _writer_finding_key("function", name) not in dropped
    ]
    functions["ok"] = (
        not functions["failing"]
        and not functions.get("ungraded")
        and int(functions.get("graded") or 0) >= int(functions.get("min_functions") or 0)
    )
    ui = (out.get("layer1") or {}).get("ui") or {}
    ui["failing"] = [
        name for name in ui.get("failing") or []
        if _writer_finding_key("ui", name) not in dropped
    ]
    not_run = [s for s in ui.get("steps") or [] if s.get("status") == "not_run"]
    ui["ok"] = bool(ui.get("ran")) and not ui["failing"] and not not_run
    hardwiring = out.get("hardwiring")
    if hardwiring is not None:
        hardwiring["findings"] = [
            row for row in hardwiring.get("findings") or []
            if _writer_finding_key("hardwiring", row.get("capability")) not in dropped
        ]
        hardwiring["clean"] = not hardwiring["findings"]
    layer2 = out.get("layer2") or {}
    layer2["verdicts"] = [
        row for row in layer2.get("verdicts") or []
        if _writer_finding_key("layer2", row.get("question")) not in dropped
    ]
    layer2["open_fails"] = [
        question for question in layer2.get("open_fails") or []
        if _writer_finding_key("layer2", question) not in dropped
    ]
    return grade_record.build_grade(
        product_id=str(out.get("product_id") or ""),
        functions=functions,
        ui=ui,
        layer2=layer2,
        hardwiring=hardwiring,
    )


def _fn_evidence(functions: Any, name: str) -> str:
    """The function grade's evidence for ``name``; empty when the grade
    offers none."""
    evidence = getattr(functions, "evidence", None)
    return str(evidence(name) or "") if callable(evidence) else ""


def default_grader_root(workspace: Path | str) -> Path:
    """The grader's own root for the product at ``workspace`` when no root is
    passed: a sibling of the Writer's workspace (``<workspace>.grader``),
    never inside it. The one derivation the grader vault and the QA brief
    (``qa.brief.qa_root``) share."""
    ws = Path(workspace)
    return ws.parent / (ws.name + ".grader")


def run_grader(
    *,
    blueprint: Mapping[str, Any],
    workspace: Path | str,
    product_id: str,
    plan_capabilities: Sequence[str],
    state_specs: Optional[Mapping[str, Any]] = None,
    route_bodies: Optional[Mapping[str, Any]] = None,
    compiled_brief: Any = None,
    supplied_text: Optional[str] = None,
    store_root: Any = None,
    base_url: Optional[str] = None,
    python: str = sys.executable,
    grader_root: Optional[Path | str] = None,
    writer_run: Optional[Mapping[str, Any]] = None,
    run_memory: str = "",
    blind_regrade_capabilities: Sequence[str] = (),
    overturned_finding_keys: Sequence[str] = (),
    level: str = "",
) -> GraderVerdict:
    """Grade the writer's tree and write the record into it. Returns the
    verdict; raises nothing (an outage is an ERROR verdict, never an
    exception the runner must guess about).

    ``plan_capabilities`` is the plan's capability list TESTER iterates;
    ``state_specs`` / ``route_bodies`` are the build state TESTER reads its
    spec from -- the function grade samples exactly what TESTER samples.
    ``level`` is recorded in the round exchange; it changes nothing here."""
    root = Path(workspace)
    blueprint = _as_mapping(blueprint)
    gradroot = Path(grader_root) if grader_root else default_grader_root(root)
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
        exchange as exchange_record,
        function_grader as fg,
        grade_record,
        grade_writer,
        layer2,
        two_dataset,
        vault,
    )
    from app.factory.build.product_grader.grade_md import render_md as render_grade_md

    exchange_log: Optional[List[Any]] = None

    def emit_exchange(handed_items: Sequence[str], handed_keys: Sequence[str]) -> None:
        """Append this round's whole exchange to the round-indexed record.
        Recording only: a write failure is logged here, never raised into
        the verdict, and nothing is read back to decide anything."""
        try:
            exchange_record.append_exchange(root, {
                "product_id": product_id,
                "level": str(level or ""),
                "shown_brief": shown_brief,
                "rendered_files": [
                    {"path": rel, "size": len(text)}
                    for rel, text in (getattr(rendered, "files", None) or {}).items()
                ],
                "withheld": dict(getattr(rendered, "withheld", None) or {}),
                "layer2_exchange": exchange_log or [],
                "grade": grade,
                "handed_to_writer": {
                    "items": [str(i) for i in handed_items],
                    "keys": [str(k) for k in handed_keys],
                },
                "ungraded": [str(u) for u in ungraded],
                "not_asked": [str(g) for g in not_asked_gaps],
                "factory_search_gap_count": len(not_asked_gaps),
            })
        except OSError:
            logger.exception("grader could not write the exchange record")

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

    # --- two-dataset: the check that RUNS the product on two datasets -----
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
        hardwiring = grade_record.hardwiring_section(verdicts)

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
    not_asked_gaps: List[str] = []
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
            l2_inputs,
            blueprint,
            _grader_complete,
            render=lambda stems, capability=False: render_product(root, first=stems, via_routes=capability),
            run_memory=run_memory,
            blind_regrade_capabilities=blind_regrade_capabilities,
            record_exchange=True,
        )
        exchange_log = l2.pop("exchange_log", None)
        evaluation = l2.get("memory_evaluation") or {}
        if evaluation.get("sampled"):
            notes += (
                "run memory blind re-grade: "
                f"{evaluation.get('disagreements', 0)} disagreements in "
                f"{evaluation.get('compared', 0)} paired answers across "
                f"{evaluation.get('sampled', 0)} sampled capabilities",
            )
        # A question asked and given no verdict, or whose call failed, is
        # owed by the Factory and quoted as ungraded -- never the writer's
        # FAIL, but an honest gap in the grade, so it still blocks.
        ungraded.extend(grade_record.unasked(l2))
        # A question the Factory's own search could not ask (its module's
        # files were not in view) is the Factory's gap: recorded in the
        # exchange record with its count and shown -- never an ungraded line,
        # never a finding, never a block on the build.
        not_asked_gaps = grade_record.not_asked(l2)
        if not_asked_gaps:
            notes += (
                f"layer 2: {len(not_asked_gaps)} question(s) the Factory's own "
                "search could not ask, recorded as the Factory's gap and not "
                "counted against the build",
            )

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
    grade = _without_overturned(grade, overturned_finding_keys)
    try:
        grade_writer.write_grade_json(root, grade)
        (root / grade_writer.GRADE_MD).write_text(render_grade_md(grade), encoding="utf-8")
    except OSError as exc:  # noqa: BLE001 -- named, and the verdict still returns
        logger.exception("grader could not write the grade record")
        if outage is None:
            outage = f"grade record could not be written: {type(exc).__name__}: {exc}"

    # --- the verdict --------------------------------------------------------
    # One exchange line per grade round, written once the round's hand-off
    # exists: the early-return paths record their own single line, and the
    # normal paths record exactly one line after the items are computed.
    if brief_blocked and not outage:
        emit_exchange((), ())
        return GraderVerdict(
            tier=NOT_CERTIFIED,
            items=(_ui_steps.BRIEF_UNREADABLE,),
            ungraded=tuple(ungraded),
            grade=grade,
            notes=notes,
        )
    if outage:
        emit_exchange((), ())
        return GraderVerdict(tier=ERROR, items=(outage,), ungraded=tuple(ungraded), grade=grade, notes=notes)

    # Deterministic reds, computed once and quoted whatever the tier. Each
    # comes from running the product, so each is the writer's.
    items: List[str] = []
    item_keys: List[str] = []
    fn_failing = [
        name for name in functions.failing
        if _writer_finding_key("function", name) not in set(overturned_finding_keys)
    ]
    # A failing function or screen step is handed on with what was checked
    # and what came back: a bare name tells the writer nothing to change.
    if not functions.ok:
        for name in fn_failing:
            items.append(_with_evidence(f"function grade FAIL: {name}", _fn_evidence(functions, name)))
            item_keys.append(_writer_finding_key("function", name))
    ui_failing = [
        name for name in ui.failing
        if _writer_finding_key("ui", name) not in set(overturned_finding_keys)
    ] if ui_ran else []
    if ui_ran:
        rows = {str(r.get("name")): r for r in getattr(ui, "steps", None) or []}
        for name in ui_failing:
            evidence = _ui_steps.step_evidence(rows.get(name) or {})
            items.append(_with_evidence(f"UI step FAIL: {name}", evidence))
            item_keys.append(_writer_finding_key("ui", name))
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
            item_keys.append(_writer_finding_key("layer2", row["question"]))
    for finding in (hardwiring or {}).get("findings") or []:
        kind = finding.get("kind") if isinstance(finding, Mapping) else ""
        if kind == "function":
            cid = str(finding.get("capability") or "")
            if _writer_finding_key("hardwiring", cid) in set(overturned_finding_keys):
                continue
            items.append(f"de-hardwire {cid}: {finding.get('verdict')}")
            item_keys.append(_writer_finding_key("hardwiring", cid))

    # A refused layer is a quoted NOT_CERTIFIED gap -- the report says what
    # it did not check, and no tier is issued over the gap.
    reasons = tuple(reason_classes(grade, cids))
    emit_exchange(items, item_keys)
    if refusal:
        return GraderVerdict(
            tier=NOT_CERTIFIED,
            items=(refusal,) + tuple(items),
            ungraded=tuple(ungraded),
            grade=grade,
            reasons=reasons,
            writer_items=tuple(items),
            writer_keys=tuple(item_keys),
            notes=notes,
            port=getattr(ui, "port", None),
        )

    # A Layer 2 that never answered is an outage -- a verdict about the run
    # (the grader could not grade), never about the tree.
    if l2.get("ran") is not True:
        return GraderVerdict(
            tier=ERROR,
            items=(f"Layer 2 did not run: {'; '.join(str(q) for q in (l2.get('open_fails') or []) + (l2.get('unasked') or []))}",),
            ungraded=tuple(ungraded),
            grade=grade,
            notes=notes,
        )

    # A refused or unrun layer blocks certification: the report says what it
    # did not check, and no tier is issued over the gap.
    if ungraded or items:
        return GraderVerdict(
            tier=NOT_CERTIFIED,
            items=tuple(items) + tuple(ungraded),
            ungraded=tuple(ungraded),
            grade=grade,
            reasons=reasons,
            writer_items=tuple(items),
            writer_keys=tuple(item_keys),
            notes=notes,
            port=getattr(ui, "port", None),
        )
    return GraderVerdict(tier=CERTIFIED, grade=grade, notes=notes)
