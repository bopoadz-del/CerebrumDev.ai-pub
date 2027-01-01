"""Chain: a small Store whose blocks call its own package ``app`` -> step 3 copies what
they run on -> a product that has an ``app`` of its own runs them -> what is changed is
put back, and the gate and the Grader read the rest.

Modules: app.factory.flow.store_files (running_files, closed, named_data, _certificate,
_packages, _spared, _beside, _module, _texts), app.factory.flow.collector (collect, shown,
_copy_store_files), app.factory.flow.factory_stamp (stamp, writer_lines, requirements_in),
app.factory.flow_store_blocks (run, load, _import, exec_module, find_spec, __getitem__,
__contains__, __iter__, __len__), app.factory.flow.factory_owned (owned_record,
refuse_changes, _marks, _changed), app.factory.flow.store_gate (certify_blocks,
_compare_store_files, check_block_certificate), app.factory.flow.grader (collect_evidence,
_collected), app.factory.flow.work_plan (plan_messages, check_plan),
app.factory.flow.brief_compiler (pulled_line).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest

from app.factory.flow import grader
from app.factory.flow.architect_order import ArchitectOrder, OrderBlock, OrderCapability, write_order
from app.factory.flow.brief_compiler import compile_brief, pulled_line
from app.factory.flow.collector import (
    COLLECTION_RELPATH,
    CollectError,
    collect,
    load_collection,
    load_seal,
    seal_collection,
    shown,
)
from app.factory.flow.factory_owned import owned_copy, owned_record, refuse_changes
from app.factory.flow.factory_stamp import STORE_RELPATH, render_constraints, writer_lines
from app.factory.flow.store_gate import PASSED, StoreGateError, certify_blocks, check_block_certificate
from app.factory.flow.work_plan import (
    BlockPlan,
    CapabilityPlan,
    PlanError,
    PlannedFile,
    WorkPlan,
    check_plan,
    plan_messages,
    write_plan,
)

#: The Store. ``ledger`` is a class in the package ``app``; ``teller`` is a package in its own folder that calls it.
STORE = {
    "app/blocks/__init__.py": "raise RuntimeError('the table of every block')\n",
    "app/core/universal_base.py": "class UniversalBlock:\n    pass\n",
    "app/core/money.py": "from . import places\nimport app.core.kept\nCENT = places.CENT\nKEEP = app.core.kept.keep\n",
    "app/core/places.py": "CENT = '0.01'\n",
    "app/core/kept.py": (
        "import json, os, threading\nfrom pathlib import Path\nONE = threading.Lock()\n"
        "def keep(row):\n"
        "    path = Path(os.environ['DATA_DIR']) / 'rows.json'\n"
        "    with ONE:\n"
        "        rows = [*(json.loads(path.read_text()) if path.is_file() else []), row]\n"
        "        path.write_text(json.dumps(rows))\n"
        "    return rows\n"
    ),
    "app/core/heavy.py": "import nobody_has_this\n",
    "app/core/unused.py": "X = 1\n",
    "app/data/fees.json": '{"fee": 3}\n',
    "app/data/unused.json": "{}\n",
    "app/blocks/ledger.py": (
        "import json\nfrom pathlib import Path\nfrom typing import TYPE_CHECKING\n"
        "from app.core.universal_base import UniversalBlock\nfrom app.core.money import CENT, KEEP\n"
        "from app.blocks import BLOCK_REGISTRY\n"
        "if TYPE_CHECKING:\n    import only_for_types\n"
        "try:\n    from app.core.heavy import x\n    import faster\nexcept ImportError:\n    x = None\n"
        "FEE = json.loads((Path(__file__).parents[1] / 'data' / 'fees.json').read_text())['fee']\n"
        "class Helper:\n    pass\n"
        "class Ledger(UniversalBlock):\n"
        "    def execute(self, amount):\n"
        "        if amount < 0:\n            raise ValueError('an amount is not negative')\n"
        "        rows = KEEP(amount + FEE)\n"
        "        return {'rows': rows, 'cent': CENT, 'x': x, 'known': sorted(BLOCK_REGISTRY), 'size': len(BLOCK_REGISTRY),\n"
        "                'here': 'ledger' in BLOCK_REGISTRY, 'gone': BLOCK_REGISTRY.get('nobody')}\n"
    ),
    "app/blocks/plain.py": "class NoBlock:\n    pass\n",
    "block_registry/ledger/block.py": (
        "from app.blocks import get_block\n\n"
        "def run(**kwargs):\n"
        "    if kwargs.get('of'):\n        return get_block(kwargs['of'])\n"
        "    return get_block('ledger')().execute(kwargs['input']['amount'])\n"
    ),
    "block_registry/ledger/requirements.txt": "SQLAlchemy>=2  # rows\nbcrypt\n",
    "block_registry/teller/block.py": (
        "import sys\nfrom pathlib import Path\n_HERE = str(Path(__file__).resolve().parent)\n"
        "if _HERE not in sys.path:\n    sys.path.insert(0, _HERE)\n"
        "from kteller.desk import total\nimport block_registry.ledger.block\n\n"
        "def run(block_id=None, **kwargs):\n"
        "    return {'total': total(block_registry.ledger.block.run(input=kwargs['input'])['rows']), 'block_id': block_id}\n"
    ),
    "block_registry/teller/kteller/__init__.py": "",
    "block_registry/teller/kteller/desk.py": "from kteller import words\nimport bcrypt\n\ndef total(rows):\n    return f'{sum(rows)} {words.UNIT}'\n",
    "block_registry/teller/kteller/words.py": "UNIT = 'coins'\n",
}
LISTS = {"ledger": {"files": ["app/blocks/__init__.py", "app/blocks/ledger.py", "app/blocks/plain.py"], "packages": ["bcrypt>=4"]}}
LEDGER = {"app/blocks/ledger.py", "app/blocks/plain.py", "app/core/universal_base.py", "app/core/money.py", "app/core/places.py",
          "app/core/kept.py", "app/data/fees.json", "block_registry/ledger/block.json", "block_registry/ledger/block.py",
          "block_registry/ledger/certificate.json", "block_registry/ledger/requirements.txt"}
TELLER = {f"block_registry/teller/{name}" for name in ("block.json", "block.py", "kteller/__init__.py", "kteller/desk.py", "kteller/words.py")}


def _store(root, more=None, lists=LISTS):
    files = {**STORE, **(more or {})}
    for block_id, said in lists.items():
        files[f"block_registry/{block_id}/certificate.json"] = said if isinstance(said, str) else json.dumps(said)
    for rel, body in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(body if isinstance(body, bytes) else body.encode("utf-8"))
    for folder in {rel.split("/")[1] for rel in files if rel.startswith("block_registry/")}:
        own = root / "block_registry" / folder
        names = sorted(p.relative_to(own).as_posix() for p in own.rglob("*") if p.is_file())
        (own / "block.json").write_text(json.dumps({"id": folder, "description": f"the {folder}", "digests": {n: "0" for n in [*names, "block.json"]}}))
    return root


def _order(ids):
    return ArchitectOrder(level="prototype", product_name="Neutral", capabilities=[
        OrderCapability(id="c1", description="d", requirements=["r"], origin="user",
                        blocks=[OrderBlock(block_id=i, usage="whole", suggestion="s") for i in ids])])


def _product(tmp_path, ids=("ledger", "teller"), **store):
    """Step 3, then a product whose own package is ``app``, with a module named as one of the Store's."""
    root = tmp_path / "product"
    got = collect(_order(ids), _store(tmp_path / "store", **store), root)
    (root / "app" / "core").mkdir(parents=True)
    (root / "app" / "__init__.py").write_text("NAME = 'mine'\n")
    (root / "app" / "core" / "money.py").write_text("import app\nCENT = app.NAME\n")
    write_order(root, _order(ids))
    write_plan(root, WorkPlan(files=[PlannedFile(path="app/__init__.py", purpose="x")],
                              capabilities=[CapabilityPlan(capability_id="c1", files=["app/__init__.py"], approach="a")]), _order(ids))
    return root, got


def _run(root, code, data):
    """*code* in a process of the product's own, which prints one JSON value."""
    data.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    done = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True, timeout=120,
                          env={**env, "DATA_DIR": str(data)})
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.splitlines()[-1])


# ---- step 3: what is copied, and what the block's line says -----------------


@pytest.mark.parametrize("ids, copied, outside, packages, can_use, notes", [
    (["ledger"], LEDGER, [], ["SQLAlchemy>=2", "bcrypt>=4"], ["faster", "only_for_types"], []),
    # it calls the other block's folder; what that one looks up in the table, no import shows
    (["teller"], TELLER | {"block_registry/ledger/block.py"}, ["bcrypt"], [], [],
     ["no certificate lists the Store files it runs on"]),
])
def test_step_3_copies_what_a_block_runs_on_and_its_line_says_the_rest(tmp_path, ids, copied, outside, packages, can_use, notes):
    root, got = _product(tmp_path, ids)
    there = {p.relative_to(root / STORE_RELPATH).as_posix() for p in (root / STORE_RELPATH).rglob("*") if p.is_file()}
    assert there == set(got.store_files) == copied
    assert all((root / STORE_RELPATH / rel).read_bytes() == (tmp_path / "store" / rel).read_bytes() for rel in there)
    entry = got.pulled[ids[0]]
    assert (entry["imports_outside"], entry["packages"], entry["can_use"], entry["notes"]) == (outside, packages, can_use, notes)
    line = pulled_line(ids[0], entry)
    for said, names in (("packages", packages), ("can also use", can_use), ("imports from outside its folder (not pulled)", outside)):
        assert (f" | {said}: {', '.join(names)}" in line) is bool(names) and (said in line) is bool(names)
    assert all(f" | {note} | files: " in line for note in notes)


@pytest.mark.parametrize("more, lists, unread, notes", [
    ({"block_registry/ledger/old.py": "print 'two'\n", "app/core/places.py": "def (:\n"}, LISTS,
     ["app/core/places.py (SyntaxError)", "old.py (SyntaxError)"], []),
    ({}, {"ledger": {"files": ["app/blocks/ledger.py", "app/gone.py", "../store/app/core/unused.py", 7]}}, [],
     ["not in the Store, though its certificate lists it: app/gone.py, ../store/app/core/unused.py"]),
    ({}, {"ledger": "not json"}, [], ["no certificate lists the Store files it runs on"]),
    ({}, {"ledger": "[]"}, [], ["no certificate lists the Store files it runs on"]),
    ({"block_registry/teller/requirements.txt": b"\xff\xfe\x00x", "block_registry/ledger/other.py": "import block_registry.teller.block\n"},
     {"ledger": {"files": ["app/blocks/ledger.py", "block_registry/teller/requirements.txt"]}}, [], []),
])
def test_what_is_lost_or_unreadable_is_a_word_on_the_line_and_stops_nothing(tmp_path, more, lists, unread, notes):
    root, got = _product(tmp_path, ["ledger"], more=more, lists=lists)
    entry = got.pulled["ledger"]
    assert (entry["unread"], entry["notes"]) == (unread, notes)
    line = pulled_line("ledger", entry)
    assert all(text in line for text in [*unread, *notes]) and line in compile_brief(_order(["ledger"]), got)
    assert (root / "factory_stamped" / "constraints.txt").read_text() == render_constraints([])


@pytest.mark.parametrize("ids, said", [(["alone"], []), (["alone", "brings"], ["heavy_thing"])])
def test_a_package_file_that_another_block_brought_runs_for_all_and_the_line_says_what_it_needs(tmp_path, ids, said):
    more = {"app/lib/__init__.py": "import heavy_thing\n", "app/lib/a.py": "A = 1\n", "app/lib/b.py": "B = 1\n",
            "block_registry/alone/block.py": "from app.lib.a import A\n", "block_registry/brings/block.py": "from app.lib.b import B\n"}
    _, got = _product(tmp_path, ids, more=more, lists={"brings": {"files": ["app/lib/__init__.py"]}})
    assert got.pulled["alone"]["imports_outside"] == said
    assert ("app/lib/__init__.py" in got.store_files) is bool(said)


@pytest.mark.parametrize("left, again", [(["ledger", "teller"], ["ledger"]), (["ledger"], ["teller"])])
def test_step_3_run_again_leaves_nothing_of_the_run_before(tmp_path, left, again):
    root, _ = _product(tmp_path, left)
    got = collect(_order(again), tmp_path / "store", root)
    assert {p.relative_to(root / STORE_RELPATH).as_posix() for p in (root / STORE_RELPATH).rglob("*") if p.is_file()} == set(got.store_files)
    shutil.rmtree(root / STORE_RELPATH)
    (root / STORE_RELPATH).write_text("a file where the folder goes\n")
    with pytest.raises(CollectError, match="the files the blocks run on could not be copied"):
        collect(_order(again), tmp_path / "store", root)


# ---- the product runs them --------------------------------------------------

THREADS = """
import json, sys, threading
import app, app.core.money
from factory_stamped.store_blocks import run
got = []
work = [lambda n=n: got.append(run("ledger", input={"amount": n})["cent"]) for n in (10, 20)]
threads = [threading.Thread(target=one) for one in work]
[t.start() for t in threads]; [t.join() for t in threads]
print(json.dumps({"got": got, "teller": run("teller", input={"amount": 30}, block_id="mine"), "app": [app.NAME, app.core.money.CENT],
                  "modules": sorted(m for m in sys.modules if m == "app" or m.startswith(("app.", "block_registry")))}))
"""
LOOP = """
import asyncio, json, sys
from factory_stamped.store_blocks import load, run
import app, app.core.money
async def one(n):
    return (await asyncio.to_thread(run, "ledger", input={"amount": n}))["cent"]
async def main():
    first = await one(10)
    inside = load("ledger").run(input={"amount": 20})["cent"]
    return [first, inside]
got = asyncio.run(main())
print(json.dumps({"got": got, "teller": run("teller", input={"amount": 30}, block_id="mine"), "app": [app.NAME, app.core.money.CENT],
                  "modules": sorted(m for m in sys.modules if m == "app" or m.startswith(("app.", "block_registry")))}))
"""
AFTER = """
import json
from factory_stamped.store_blocks import run
said = run("ledger", input={"amount": 0})
said["cls"], said["none"] = run("ledger", of="ledger").__name__, [run("ledger", of=n) for n in ("nobody", "../core/kept", "plain")]
from cerebrum_store.app.blocks import BLOCK_REGISTRY
said["no_class"] = []
for name in ("nobody", "plain"):
    try: BLOCK_REGISTRY[name]
    except KeyError as exc: said["no_class"].append(exc.args[0])
try: run("ledger", input={"amount": -1})
except ValueError as exc: said["refused"] = str(exc)
print(json.dumps(said))
"""


@pytest.mark.parametrize("code", [THREADS, LOOP], ids=["two threads", "a running event loop"])
def test_a_product_named_app_runs_them_and_the_next_process_finds_the_records(tmp_path, code):
    # bcrypt is what the teller needs; a product installs it, here it is a file beside the app
    root, _ = _product(tmp_path)
    (root / "bcrypt.py").write_text("")
    said = _run(root, code, tmp_path / "data")
    assert said == {"got": ["0.01", "0.01"], "teller": {"total": "69 coins", "block_id": "mine"}, "app": ["mine", "mine"],
                    "modules": ["app", "app.core", "app.core.money"]}
    said = _run(root, AFTER, tmp_path / "data")
    assert sorted(said["rows"][:2]) == [13, 23] and said["rows"][2:] == [33, 3]
    assert (said["x"], said["known"], said["size"], said["here"], said["gone"]) == (None, ["ledger", "plain"], 2, True, None)
    assert (said["cls"], said["none"], said["refused"]) == ("Ledger", [None, None, None], "an amount is not negative")
    assert said["no_class"] == ["nobody", "plain"]


ON_THE_LOOP = """
import asyncio, json
from factory_stamped.store_blocks import arun, run
BLOCK, SAID = {block!r}, {said!r}
async def main():
    try:
        run(BLOCK, **SAID)
        held = None
    except RuntimeError as exc:
        held = str(exc)
    served = []
    async def another_request():
        served.append(True)
    answer, _ = await asyncio.gather(arun(BLOCK, **SAID), another_request())
    return held, answer, served
held, answer, served = asyncio.run(main())
print(json.dumps({{"held": held, "answer": answer, "served": served, "off_the_loop": run(BLOCK, **SAID)}}))
"""


@pytest.mark.parametrize("block, said, answer", [
    ("ledger", {"input": {"amount": 10}}, {"cent": "0.01"}),
    ("teller", {"input": {"amount": 30}, "block_id": "mine"}, {"block_id": "mine"}),
], ids=["ledger", "teller"])
def test_a_block_call_on_the_servers_own_thread_is_refused_and_arun_holds_nobody_else(tmp_path, block, said, answer):
    root, _ = _product(tmp_path)
    (root / "bcrypt.py").write_text("")
    got = _run(root, ON_THE_LOOP.format(block=block, said=said), tmp_path / "data")
    assert got["held"] == ("run() was called on the server's own thread and would hold every other request: "
                           "from an async route write `await arun(...)`")
    # arun runs it on a thread of its own, where run is no refusal; off the loop run answers as before.
    assert got["served"] == [True] and {k: got["answer"][k] for k in answer} == answer
    assert {k: got["off_the_loop"][k] for k in answer} == answer


# ---- after a pass: put back, the gate, the Grader, the plan ------------------


def _change(path):
    path.write_text("CENT = 'cheaper'\n")


def _folder_to_file(path):
    shutil.rmtree(path.parent)
    path.parent.write_text("a file where the folder was\n")


@pytest.mark.parametrize("touch, fault, named", [
    (_change, "app/core/money.py: changed", {"app/core/money.py was modified"}),
    (lambda path: path.unlink(), "app/core/money.py: missing", {"app/core/money.py was deleted"}),
    (_folder_to_file, "app/core/money.py: missing",
     {"app/core was created", *(f"app/core/{n}.py was deleted" for n in ("kept", "money", "places", "universal_base"))}),
])
def test_a_changed_store_file_is_caught_by_the_gate_and_put_back_after_the_pass(tmp_path, touch, fault, named):
    root, _ = _product(tmp_path)
    seal_collection(root, tmp_path / "qa")
    record = owned_record(root)
    kept = owned_copy(root, record)
    touch(root / STORE_RELPATH / "app" / "core" / "money.py")

    def gate():
        return check_block_certificate(certify_blocks(root, tmp_path / "store", "b" * 32, load_seal(tmp_path / "qa")))
    before = gate()
    assert before.state != PASSED and fault in before.reasons[0] and "vendor/store" in before.reasons[0]
    refused = refuse_changes(root, record, kept)
    assert {line.split(":")[0].removeprefix("vendor/store/") for line in refused} == named
    assert (gate().state, gate().reasons, gate().advisory) == (PASSED, [], [])
    assert refuse_changes(root, record, kept) == []


@pytest.mark.parametrize("rel, read", [("app/output/report.json", False), ("block_registry/ledger/cache.txt", False), ("app/core/extra.py", True)])
def test_a_file_written_beside_the_code_is_a_fact_and_no_fault(tmp_path, rel, read):
    root, got = _product(tmp_path)
    seal_collection(root, tmp_path / "qa")
    first = owned_record(root)
    written = root / STORE_RELPATH / rel
    written.parent.mkdir(parents=True, exist_ok=True)
    written.write_text("made by a block when it ran\n")
    assert refuse_changes(root, first, owned_copy(root, first)) == [] and written.is_file()
    # the next pass begins with it there, and the block writes it anew
    second = owned_record(root)
    written.write_text("made again\n")
    assert second == first and refuse_changes(root, second, owned_copy(root, second)) == []
    gate = check_block_certificate(certify_blocks(root, tmp_path / "store", "b" * 32, load_seal(tmp_path / "qa")))
    assert (gate.state, gate.reasons) == (PASSED, [])
    assert gate.advisory == [f"to know: beside the Store's files in vendor/store stand {rel}"]
    shown_files = grader.collect_evidence(root, max_bytes=100_000)
    copies = shown_files.pop(grader.COPIES_ENTRY)
    assert f"\nvendor/store/: {len(got.store_files)} files the blocks run on" in copies and copies.endswith(f"put there since: vendor/store/{rel}")
    # code there is somebody's own, so the Grader reads it
    assert [name for name in shown_files if name.startswith("vendor/store")] == [f"vendor/store/{rel}"] * read and "app/__init__.py" in shown_files


@pytest.mark.parametrize("ids", [["ledger"], ["ledger", "teller"]])
def test_the_writer_reads_how_to_call_them_and_a_count_of_the_files_not_their_names(tmp_path, ids):
    root, got = _product(tmp_path, ids)
    text = (root / COLLECTION_RELPATH).read_text(encoding="utf-8")
    assert json.loads(text)["store_files"] == load_collection(root).store_files == got.store_files
    brief = compile_brief(_order(ids), got)
    system, user = (m["content"] for m in plan_messages(brief, text, _order(ids), got, "prototype", factory_files=writer_lines(root)))
    assert "from factory_stamped.store_blocks import arun, run, load" in system and "DATA_DIR" in system
    # What holds every other request is said, and how an async route calls a block instead.
    assert "on the server's own thread it would hold every other request: `run` called there raises" in system
    assert 'from an `async def` route you write `await arun("<block id>", input={...}, ...)`' in system
    assert "read the block's code in the file it imports, under vendor/store/" in system
    assert "- Copy factory_stamped/ and the whole of vendor/store/ into the product image.\n- No .dockerignore" in system
    assert f'"store_files": "{len(got.store_files)} files in vendor/store/, the Store\'s own"' in user
    assert "app/core/places.py" not in user and shown(text).rstrip("\n") in user
    plan = WorkPlan(files=[PlannedFile(path=p, purpose="x") for p in ("app/main.py", "vendor/store/app/core/money.py")],
                    capabilities=[CapabilityPlan(capability_id="c1", files=["app/main.py"], approach="a")],
                    blocks=[BlockPlan(block_id=i, decision="use_whole", how="h") for i in ids])
    with pytest.raises(PlanError, match="never edited.*vendor/store/app/core/money.py"):
        check_plan(plan, _order(ids), got)


@pytest.mark.parametrize("sealed", [True, False])
def test_a_build_that_began_before_there_were_store_files_goes_on_and_passes(tmp_path, sealed):
    root, got = _product(tmp_path)
    shutil.rmtree(root / STORE_RELPATH)
    (root / "factory_stamped" / "store_blocks.py").unlink()
    old = json.loads((root / COLLECTION_RELPATH).read_text(encoding="utf-8"))
    del old["store_files"]
    for entry in old["pulled"].values():
        for name in ("packages", "can_use", "notes"):
            del entry[name]
        entry["imports_outside"], entry["unread"] = ["app.blocks"], ["bad.py (SyntaxError)"]
    text = json.dumps(old, indent=2, sort_keys=True) + "\n"
    (root / COLLECTION_RELPATH).write_bytes(text.encode("utf-8"))
    collection = load_collection(root)
    assert collection.store_files == {} and shown(text) == text
    assert pulled_line("ledger", collection.pulled["ledger"]).endswith(
        " | imports from outside its folder (not pulled): app.blocks | files not read for imports: bad.py (SyntaxError)"
        " | files: vendor/blocks/ledger")
    assert not [line for line in writer_lines(root) if "store" in line]
    record = owned_record(root)
    assert record and refuse_changes(root, record, owned_copy(root, record)) == []
    seal_collection(root, tmp_path / "qa")
    seal = load_seal(tmp_path / "qa") if sealed else None
    certificate = certify_blocks(root, tmp_path / "store", "b" * 32, seal)
    assert [e["block_id"] for e in certificate["fetched"]] == ["ledger", "teller"]
    assert check_block_certificate(certificate).state == PASSED
    assert "vendor/store" not in grader.collect_evidence(root, max_bytes=100_000)[grader.COPIES_ENTRY]


@pytest.mark.parametrize("name", ["packs", "store_files"])
def test_a_list_with_a_part_that_is_no_object_is_refused_by_name(tmp_path, name):
    root, _ = _product(tmp_path)
    listed = json.loads((root / COLLECTION_RELPATH).read_text(encoding="utf-8"))
    (root / COLLECTION_RELPATH).write_text(json.dumps({**listed, name: ["x"]}), encoding="utf-8")
    with pytest.raises(StoreGateError, match=f"has a {name} that is not an object"):
        certify_blocks(root, tmp_path / "store", "b" * 32)
