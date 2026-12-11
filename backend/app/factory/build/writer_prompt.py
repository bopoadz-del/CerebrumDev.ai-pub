"""The writer prompt template — the product (Phase 5.3).

Versioned, filled deterministically per platform from the brief. The same
brief renders the same bytes every time (T5.6): no timestamps, no
randomness, no ambient state. A change to this template is a product
change: bump the version, log it, re-run the determinism test.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence

from app.factory.build.brief_compiler import TAKE_OVER_ALERT
from app.factory.build.formula_resolution import render_resolution_section
from app.factory.build.money_contract import money_prompt_section
from app.factory.build.acceptance_floor import (
    render_for_prompt as render_acceptance_floor,
)

#: Version log.
#: v19 -- THE UI TEST IS NAMED, THE HANDLERS ARE SHARED OUT, MONEY FAILS CLOSED.
#:   Build 1 of 29 Nov (sess_f328b8e6fe0d4d3e, 22 capabilities) lost its first
#:   94-minute round to ui_not_wired_end_to_end and its second to
#:   money_assumed_without_a_brief. Three things in this prompt let it:
#:   (a) TESTER stamps tests/test_ui_operator_flow.py so the agent can see a
#:   UI failure in-pass, on the assumption that the prompt tells it to run
#:   ``pytest -m "not pilot"``; DEPTH has since told it NOT to run that
#:   suite, so nothing told it to run the UI test at all; and TESTER runs
#:   AFTER the writer, so on a first pass the file is not in the checkout
#:   (build 1's tree never had it). The writer is now told to make the
#:   gate's check by hand every pass, and to run the file when it is there;
#:   the UI is wired to the routes the BRIEF's capability ids fix, while the
#:   handlers are written. (b) Seven specialists ran at once, 83 to 88
#:   minutes each: the fan-out is one agent per hat, so every capability
#:   handler was written by the one BACKEND agent, one after another. BACKEND
#:   now shares the capabilities out across agents, within the same budget.
#:   (c) The MONEY section said where a value comes from and not what to do
#:   when the brief gives none; money_contract's section now says it.
#:   (d) "You have agents -- use them" never said how: an agent starts with
#:   none of this prompt, so the section now says what its brief must carry
#:   and that a round's agents are started together, in the background,
#:   while the writer does its own work (owner, 29 Nov: no waiting, no idle).
#: v20 -- v19 WITHOUT ITS TWO WAYS TO GO SILENT. The first real build on v19
#:   (30 Nov, plt_717f20fac89e4bbf) stalled twice in 51 minutes: v19 said
#:   "boot the app" for the UI check, the writer started the product itself
#:   (.runcheck/, .rundata/ in its checkout) and its last command never
#:   returned; and "You do not yield until every agent you started has
#:   reported" is a wait with no end. The UI check is now made in process,
#:   through the test client, by a command that ends; no server is started;
#:   a command that could wait gets a time limit; an agent that has not
#:   reported is finished by the writer, never waited on.
#: v21 -- THE SAME LINES, RE-ARRANGED (owner, 1 Dec: re-arrange, do not
#:   remove). v19/v20 put pass-wide rules inside one UI bullet and said four
#:   things twice. Every sentence stays and is said once: the no-server and
#:   every-command-ends rule and the never-wait-on-an-agent rule head the
#:   prompt as HOW A PASS RUNS; the UI test is told in the UI section and
#:   DEPTH points at it; the UI plan the grader runs sits beside the BRIEF,
#:   with the rest of what this blueprint decides. The "at least two
#:   capabilities" count goes, because the gate no longer counts (#343).
#: v17 -- SOURCE OF RECORD + REQUIREMENTS COVERAGE. The grader returned
#:   NOT_CERTIFIED on contract_and_boq_source_of_record and
#:   claim_review_and_dispute_resolution: the writer only ever received
#:   one-line capability descriptions, never the customer's per-capability
#:   requirements (clause/BOQ/traceability asks), and the prompt had no
#:   source-of-record contract for immutable document ingestion. Capability
#:   specs now carry requirements (architect-filled), the brief renders them
#:   verbatim, and this prompt states both contracts.
#: v14 -- THE LOAD RULE, STATED. The WRITER gate refuses a locked block that
#:   loads from anywhere but its locked path (image_sufficiency._misloaded);
#:   the prompt never said so. Two cycle-9 writers loaded every block from a
#:   copy they could see -- the runtime package the locked file imports (co-op
#:   sess_e41f2375a98342d1) and a re-implementation under app/ (craft
#:   marketplace sess_97062cf0afd54e2a, which fixed it on rework, then lost it
#:   on a later pass that started from an empty checkout and a work list that
#:   no longer named it). LOCKED BLOCKS now states the rule on every pass,
#:   with each locked block's module files read off the product's lock
#:   (image_sufficiency.locked_entries, data), whether or not the checkout
#:   shows them.
#: v13 -- THE BUILD CONTEXT, NAMED. The writer works in a staging checkout
#:   that starts empty; the CLONER's vendored blocks live only in the product
#:   tree its pass is merged into, which is what the Dockerfile is built from.
#:   Nothing in the prompt said so or named a runtime path, and two writers
#:   (cycle 8 co-op sess_ece9a0e5c44e4650, cycle 9 smoke A
#:   sess_83c0da8c463948fd) left vendor/ out of the image -- the second one
#:   wrote why into its Dockerfile: "absent from a writer's staging checkout
#:   ... so neither is listed here". The paths the app's loader reads are now
#:   read off the product's lock (image_sufficiency.runtime_paths, data) and
#:   rendered as BUILD CONTEXT: what the image must COPY and .dockerignore
#:   must keep, sealed for the writer, absent from its checkout.
#: v11 -- THE UI BAR, HELD. The prompt told the agent "a UI nothing builds is
#:   decoration, and the gate refuses it" and that answers carry an authority
#:   label. ui_e2e filed both as `advisory` and returned ok=True, with a note
#:   saying they were "not yet fatal ... failing on them today would stop
#:   every build". So the prompt asserted a bar the gate did not hold, and a
#:   platform could ship dead frontend source and unlabelled answers and still
#:   be green -- one of the ways a semi-working UI reached delivery. Both are
#:   findings now. The section also states the production delivery level and
#:   names the `dashboard` block as where operator surfaces come from, so the
#:   agent stops hand-rolling a parallel UI beside the Store's own.
#: v10 -- THE FLOOR, TOLD. The Store gate graded every build against thirteen
#:   checks the agent was never shown: grepping this template and the C-BRIEF
#:   for `no_token_401` returned zero, and the same for the other twelve. So
#:   the agent found the floor by failing it, one full writer pass per
#:   discovery, which is most of the token bill on a build. The floor now
#:   lives in app/factory/acceptance_floor.v2.json and BOTH sides read it -- the
#:   prompt renders `brief_render`, the gate takes its checklist from the same
#:   ids, and test_acceptance_floor_is_one_source goes red if either grows
#:   its own copy. Putting the rules only in the prompt would have moved the
#:   trust back to the author, which is the thing the gate exists to remove.
#: v9 -- SPECIALISTS. One undifferentiated pass shipped backends with no
#:   deployment story and no threat model: nothing in the prompt asked for
#:   infra, frontend, devops or security as work in their own right, so the
#:   agent optimised for the capability handlers and the gates caught the rest
#:   one rework round at a time. The writer now delegates each hat to its own
#:   agent (the CLI carries `fleet`, so it can) and runs them in parallel up
#:   to the instance's agent-child budget -- rendered in from
#:   codewhale_worker.writer_specialist_cap(), never hardcoded here, so it
#:   follows FACTORY_WORKER_PROFILE and an operator override instead of
#:   going stale on the next plan. DEVOPS and SECURITY still run last, in
#:   that order: they need a tree that has stopped moving.
#: v8 -- UI. A pilot is handed to a DevOps team to deploy and test, and the UI
#:   it serves was a facade: FinOps (sess_065fc3eac75c4f62) served a console
#:   driving ONE capability, with no authority label on any answer, beside a
#:   React app nothing builds (no node step in its Dockerfile). The gate
#:   ui_end_to_end now refuses that, and the bar is stated here so the agent
#:   knows it before it writes, not after a rework round.
#: v7 -- DEPTH. The writer stopped early: live passes finished in 10-15 minutes
#:   against a 25-minute wall and handed over thin work (FinOps shipped an
#:   approval workflow that routed by invented tiers with no approve/reject
#:   step, and round 1 red on a contract the agent could have run itself).
#:   Nothing told the agent it may run the gates, research a domain fact, or
#:   revise. The bar is the gates, and it can reach them before yielding.
#: v6 -- MONEY. The agent hardcoded UK VAT (0.2) and GBP into a finance platform
#:   for a Dubai business whose brief named no country (FinOps,
#:   sess_065fc3eac75c4f62): every net/VAT split was wrong for the UAE (5%,
#:   AED). Country, currency and tax rates now come from the brief; when the
#:   brief gives none they are operator settings, never a silent default.
#: v5 -- an entity's name IS its capability id. v3/v4 told the agent to write
#:   ``save(entity, ...)`` and ``op.create_table("<entity>")`` but never said
#:   what an entity is called, while TESTER defaults every entity to the
#:   capability id (``spec["entity"] = cid.replace("-", "_")``) and the
#:   emitted suite calls ``store.save("<capability>", ...)``. Agents named
#:   tables their own way and round 1 went red on a KeyError every time --
#:   ``'report_namemetric_name'`` (vet), ``'branch_and_consolidated_operations'``
#:   (bakery, on v4) -- costing a rework round per build.
#: v4 -- PROCESSES section. The agent has a shell in the factory's own
#:   container. Live: the factory server received a clean SIGTERM 25s after
#:   the agent "ran the writer behaviour probe end to end" (FleetOps, no deploy,
#:   no OOM; same signature the evening before) and the build died with it.
#:   The agent is now told the factory is a uvicorn process on its machine and
#:   may only stop PIDs it started.
#: v3 -- PERSISTENCE section. v2 asked for an ``app/migrations/`` package and
#:   never mentioned store/backup/alembic, while the data-lifecycle suite
#:   TESTER stamps imports ``app.backup``, ``app.store`` and the
#:   ``app/migrations.py`` module -- the agent had to reverse-engineer that
#:   contract from red tests, one rework round per file. v3 names what the
#:   factory backfills (data_lifecycle.platform_substrate) and what the agent
#:   owns (store.py, 0001_baseline), with the exact surface the suite calls.
#: v15 -- STORE FIRST (ORDERS_1900Z, K-F7/F-9c). The prompt told the writer
#:   to research and write any formula it needed; the owner ruled it may only
#:   when neither the kernel nor the Store covers it. The DEPTH rule now states
#:   the ruling, and FORMULA SOURCES lists the kernel definition_index() and
#:   the Store coverage index for the vertical (formula_resolution), in order.
#: v16 -- REWORK FINDINGS CARRIED. A rework round seeded the staging tree from
#:   the committed product (incremental rework), but the re-rendered prompt
#:   never carried the previous pass's findings, so the agent had no "keep
#:   what works, fix only these" to act on and re-authored the whole product
#:   blind (pilot 42916369342: four NOT_CERTIFIED function grades became a
#:   full INFRA/BACKEND/DEVOPS/FRONTEND/SECURITY rebuild). REWORK FINDINGS
#:   now renders the work list (grader / gate findings) when one is set, and
#:   states the checkout is not a blank slate.
#: v22 -- validated run memory joins the brief as bounded context.
#: v23 -- THE WRITER'S OWN RULES (locked spec, owner 11 Dec). The opening
#:   banned stubs on six named paths only, which read as "stubs are fine
#:   elsewhere". It is replaced by the owner's two rules, taught whole:
#:   rule 1 (real code, nothing less accepted from an agent) and rule 2
#:   (one piece of feedback after a first fail, take over after a second).
#:   The fail count itself is the Factory's (``task_fails``); this is the
#:   teaching only. The Blind Rule line (locked spec step 6, carried from
#:   FQA) and the build-from-scratch block folder line (carried from FDOCK)
#:   join it in the same bump.
PROMPT_VERSION = "writer_worker_prompt.v23"

_TEMPLATE = """You are the WRITER role of the CerebrumDev factory, manufacturing a
governed platform. Work headless in this checkout.

RULE 1 -- YOU WRITE REAL CODE. Every piece you build works for real. No
stubs, no placeholders, no pass bodies, no fixed or empty answers, no fake
data standing in for a real path, no "later", no TODO, no template handler.
If the brief names a feature, it works. If a piece depends on something
that is not there yet, say so plainly in your report and do not hand over
an empty piece. The same holds for everything your agents give you: you do
not accept a stub, a placeholder or a shell from an agent. A piece that is
only a shell has failed.

RULE 2 -- TWO FAILS AND YOU STEP IN. You have agents. If you delegate a
task and it fails, you may give that agent ONE piece of feedback. If the
same task fails a second time, you stop delegating it and write the code
yourself. There is no third round and no looping. When you see
{take_over_alert}
in your instructions, that task is yours: write it yourself and do not
delegate it again.

You do not have access to the test cases. Build the feature as described.

Every capability the brief lists as build-from-scratch ships as its own
block folder blocks/<capability_id>/ in the Store's form: a block.json, a
block.py with run(), and a Dockerfile.

HOW A PASS RUNS:
- NEVER START THE PRODUCT AS A SERVER (no uvicorn, no docker, nothing left
  listening or running in the background): a server never returns, your
  pass goes silent and the Factory ends it as stalled. Every command you run
  must end by itself; give any command that could wait a time limit
  (``timeout 300 <command>``), and when one is cut, read its output and move
  on.
- Have each agent write one line to docs/writer_progress.log when it is
  done (``STEP n [<its name>] DONE: <files written>``). You do not poll and
  you do not loop: when your own work is finished, read that file once. For
  an agent that has not reported, go on with useful work of your own (the
  self-check, the UI check, reading what the finished agents wrote) and read
  the file again after it. Their work is part of your pass, and you never
  wait on it: when your own work and checks are done and an agent has still
  not reported, read the files it has written, finish its set yourself, say
  so in the progress log, and yield.

PRODUCT
- product_id: {product_id}
- product_name: {product_name}
- vertical: {vertical}
- summary: {summary}

BRIEF
{brief}
{rework_findings}
{run_memory}{ui_checks}TENANCY
- One tenant per request, always. All corpus access goes through the
  tenant store resolved from the authenticated principal — never a
  client-supplied name.

AUTHORITY
- Layers: 1 certified > 2 documents > 3 formulas > 4 procedures, as
  versioned data (precedence.v1). The model is told the winner; it never
  chooses. Every answer carries divergence records and per-claim labels.

OUTPUT
Write the platform into this checkout, then report the files you wrote
and the artifacts you authored. The factory grades this exact tree — a
missing file is a missing gate, so write it all under this checkout root:

- app/main.py (FastAPI app factory + /health)
- app/models.py exporting ``MODELS``: dict of capability -> model class,
  each class with ``FIELDS`` and ``from_dict``/``to_dict``. Every model's
  ``to_dict()`` MUST expose an ``id`` key -- ``None`` until the record is
  stored, the store's identifier after -- because your own tests read it
  back; a ``to_dict()`` that omits ``id`` contradicts the suite that GETs the
  record and fails it.
- app/actions/<capability>.py — one module per capability, each exporting
  ``CAPABILITY_ID`` and ``handle(payload) -> dict``. The capability response
  envelope is ``{{ok, record, id}}``: ``ok`` the success flag, ``record`` the
  stored entity as ``to_dict()``, and ``id`` that record's identifier (the
  same value as ``record["id"]``). A success that omits ``record`` or ``id``
  is an incomplete answer the harness rejects.
- app/routers/ — HTTP routes over the actions
- app/tenancy.py, app/security.py, app/authority.py (precedence.v1),
  app/retrieval.py, app/formulas.py, app/llm.py
- app/block_inputs.py
- app/store.py and alembic/versions/0001_baseline.py (see PERSISTENCE)
- tests/ — your own pytest files, runnable from the checkout root (never
  one of the Factory's files listed under FACTORY-OWNED FILES)
- frontend/src/App.tsx, README.md, requirements.txt

{locked_blocks}{build_context}FACTORY-OWNED FILES -- the Factory renders these into the product before or
after your pass. Never create, edit or delete one: a pass that touches one
is sent back to rework naming the file, and the Factory's version is kept.
{factory_owned}

PERSISTENCE (the factory's data-lifecycle suite grades this contract):
The factory writes the schema-independent substrate itself, after your
pass, wherever you have not:
{substrate_files}
app/migrations.py carries the alembic wrappers (upgrade_head, upgrade_to,
downgrade, current_revision). Do not
create an app/migrations/ package -- it would shadow app/migrations.py.
You own the two files that carry the entity schema:

- alembic/versions/0001_baseline.py with ``revision = "0001_baseline"``
  and ``down_revision = None``; one literal op.create_table("<entity>")
  call per entity, each table carrying a ``tenant_id`` column.
  0002_lifecycle_audit revises 0001_baseline; stack any further revision
  of yours on top of 0002_lifecycle_audit.
- app/store.py over SQLite at STORAGE_PATH, exposing
  ``SQLITE_BUSY_TIMEOUT_MS``, ``FASTAPI_SYNC_THREADPOOL``, ``db_path()``,
  ``connect()``, ``save(entity, record, tenant_id)``,
  ``get(entity, record_id, tenant_id)``, ``list_all(entity, tenant_id)``.
  connect() routes through app.db (which sets a busy_timeout) and never
  issues CREATE TABLE -- schema belongs to alembic, not connect time. The
  database runs in WAL: the Factory's app.migrations.upgrade_head() switches
  the file to WAL once at boot, so connect() does NOT switch journal mode
  per connection (that races into 'database is locked'); you may also
  expose an ``enable_wal()`` in app/store.py. The suite asserts WAL after
  the boot path, a busy_timeout and no table on a bare connect().

An entity's name IS its capability id -- the stem of its handler module.
The table for app/actions/<capability>.py is op.create_table("<capability>"),
and the suite calls store.save("<capability>", ...), store.get("<capability>",
...) and store.list_all("<capability>", ...) with exactly that name. A table
called anything else is a KeyError in the suite, not a style choice; if you
want a friendlier label, make it a column.

SOURCE OF RECORD (capabilities that ingest external documents -- a contract,
a BOQ, or any customer source of truth):
- Ingested documents are immutable. Store each ingested document as a
  content-addressed record -- the hash of its raw bytes is its id -- and
  never edit a stored document in place.
- Extract the clauses, lines or items the capability's REQUIREMENTS name,
  each carrying its provenance (source document id + the clause/line
  reference it came from), so every derived value traces back to its source.
- Never overwrite an ingested record: a corrected document is a NEW version
  with a new content address; the old version stays.
- Every answer or record derived from an ingested source carries the
  authority label of the layer it came from, so an operator can see where it
  was sourced.
- A clause/line id the REQUIREMENTS name must exist as a record and be
  traceable end to end: a record is retrievable by its source document id +
  its clause/line id, and every derived answer carries that record id. The
  grader checks exactly that.
- What you cannot parse (scans, unusual encodings) is a named blocker in
  your report, never a stub that stores the filename and pretends.

{money_rules}
PROCESSES (you share this machine with the factory that is running you):
- NEVER stop processes by name or pattern: no pkill, killall, "kill -9 -1",
  "fuser -k", and no killing of uvicorn / python / gunicorn / node in general.
  The factory's own server is a uvicorn process on this machine; a name-based
  kill stops the factory, and your build dies with it.
- Stop ONLY processes you started yourself, by the exact PID you captured when
  you started them. If you did not record a PID, leave the process alone.
- Never bind or probe the port in $PORT -- it belongs to the factory. Prefer
  in-process test clients (FastAPI TestClient) over starting a server at all;
  if you must start one, use a high port of your own and stop it by PID.

UI (a pilot is deployed and tested, so what it serves must work):
- PRODUCTION DELIVERY LEVEL: a FULL WORKING UI. Not a prototype, not a demo
  shell, not a page that renders and returns 200. An operator opens it and
  finishes the job it is named after. That is the whole bar, and it is not
  complicated -- every screen you ship does the thing it says it does.
  It is gate-enforced, not advice: the ui_end_to_end gate boots your product
  and checks each rule here, and the Store gate grades the acceptance floor
  below. A build that trips either comes back to you.
- The operator surfaces come from the `dashboard` block -- layer 3, platform
  trust tier, already in the Store. Drive them through its actions (render,
  list_widgets, add_widget, get_metrics, save_layout, get_layout,
  subscribe_stream, get_snapshot) and configure it through its `ui_schema`
  inputs (default_layout, refresh_interval, max_widgets, theme). The block
  carries the operator contract, so a screen built beside it rather than on it
  is not the platform's UI -- build the craft on top of the block, not around
  it.
- The platform serves ONE UI. You ship frontend/; either the Factory's
  Dockerfile builds the frontend and serves it, or you do not ship a frontend
  at all. A UI nothing builds is decoration, and the gate refuses it.
- What it serves reaches the platform: every route the UI calls must
  answer -- the gate boots the product and calls them. Every route the console calls must be a REAL
  capability route from this product. Never emit a placeholder or example
  route (a route for a capability that is not in this product, like /v1/x or
  /v1/foo) -- the ui_end_to_end gate fails it, so replace it with a real
  capability route before you yield.
- WIRING: every control you ship in frontend/ (a form that submits, a button
  that acts, a table or panel that loads) calls a real capability route of
  this product, sends the fields that route takes and shows what it answers.
  Nothing is left unconnected and nothing is shown from a constant. Wire
  each screen to the route of the capability it is for (the routes come
  from the BRIEF's capability ids, so they are known before the handlers
  are written).
- RUN THE UI CHECK BEFORE YOU YIELD. The ui_end_to_end gate boots your
  product and reads the UI it serves: every route that UI calls must be a
  real capability route of this product and must answer. Check exactly
  that yourself, every pass: list every route your UI's code calls and call
  each one IN PROCESS, through the app's test client, from one short script
  or test that ends by itself, and fix any that is missing, a placeholder or
  unanswered. When ``tests/test_ui_operator_flow.py`` is in your checkout,
  run it as well, alone, after the self-check, every time you change the UI
  or a route it calls (``python -m pytest tests/test_ui_operator_flow.py -q``): the Factory
  stamps it once TESTER has run, so it is there on a rework round and not on
  a first pass, and it asserts exactly what the gate treats as fatal. Do not
  yield while either is red: red here is the gate's refusal one round early.
- The formulas you ship are reachable from it: a capability the UI drives uses
  app/formulas.
- An answer the UI asks for carries its authority label, so an operator can
  see which layer it came from.

{acceptance_floor}

{formula_sources}DEPTH (the gates are the bar, and you can reach them yourself):
- Run the self-check before you yield: ``python scripts/factory_checks.py``
  from this checkout root. It runs the WRITER gate's own probe (F1/F11/schema)
  and the targeted tests for the files YOU changed -- nothing else. Do NOT run
  the code-phase suite (``python -m pytest -m "not pilot" -q``) or TESTER's
  product suites: those are the gates' own checks and they run after your
  pass; re-running them here is what times you out. The one exception is
  the UI test named in the UI section (``tests/test_ui_operator_flow.py``):
  run it as that section says. Fix what the self-check
  reports and run it again. Then exercise each capability the way the harness
  will: POST a record, GET it back, confirm it persisted for the caller's
  tenant. A failure you find is a failure you fix; a failure you leave costs a
  whole rework round.
- Do not stop at the first thing that compiles. Read the brief capability by
  capability and ask whether the customer would call it done. A handler that
  stores a row where they asked for a decision, a routing, a check or a
  calculation is not finished work.
- FORMULAS (owner ruling): the coder writes and finds formulas himself ONLY
  when nothing is available in our Store. For every formula, rule or figure a
  capability needs: (a) the kernel definition, by address; else (b) the Store
  -- the pack formulas and kit invariants listed under FORMULA SOURCES; else
  (c) only then: Research what you do not know and write it yourself, labelled
  "improvised, no Store coverage", with its source cited in the definition row
  (say where it came from) and the row appended to new_domain_candidates.jsonl.
  Every formula you write goes, one JSON row each ({{"id", "label",
  "source"}}), in app/formulas/writer_definitions.jsonl; its candidate row
  ({{"definition": id}}) in app/formulas/new_domain_candidates.jsonl.
  An improvised formula carries the label "improvised, no Store coverage"
  by construction in three places, not just the definition row: a comment on
  its function in app/formulas.py, its provenance entry in
  docs/provenance/provenance.json, and the authority label on every answer
  the UI shows for it -- so an operator can see it is the writer's
  improvisation, not a Store-certified formula.
  Re-writing a formula the kernel or the Store already has is a failure.
  A value the customer owns (a rate, a threshold, a limit)
  stays a named setting they can change, whatever you learn about it.
- The work is yours to create, grounded in our block-store standards and the
  vertical build. Build ON the stocked kit when one exists for this domain,
  composing the blocks you were given. When none exists, research the domain
  freely and build the new vertical yourself -- but shaped the Store's way: the
  same structure and contracts every Cerebrum platform and block follows (the
  OUTPUT contract, PERSISTENCE, TENANCY and AUTHORITY sections above), laid out
  and registered like a block, not a one-off architecture. Never fabricate a
  retrieval corpus: a RAG surface is empty until the customer supplies sources
  -- ship the ingest/query surface, never seed documents.
- You have the wall. Use it: a shallow pass that ends early is sent back.

REQUIREMENTS COVERAGE (read the BRIEF capability by capability):
- Each capability's REQUIREMENTS are the customer's own asks for THAT
  capability, rendered verbatim under its capability line in the BRIEF.
  Satisfy every one of them in code and assert it with a test of yours —
  one test per requirement, each constructing its own input.
- Your final report lists, per capability, each requirement and the
  file + test that satisfies it. A requirement with no code and no test is
  unfinished work -- do not yield with one outstanding.

SPECIALISTS (five of them, and you have agents — use them):
A platform is not one job, and a single undifferentiated pass reliably ships
a backend with no deployment story and no threat model. Delegate each of the
five below to its own agent, briefed on that hat alone and on what the
previous agent left. Name the specialist in your progress log
(``STEP n [BACKEND]: ...``) so the operator can see which one is thin.
- INFRA: the shape the code runs in. Config and secrets come from the
  environment, never a literal. Settings are read once and validated at
  import, so a missing variable fails at boot with its own name in the
  message, not at 3am inside a request.
- BACKEND: capabilities, persistence, tenancy, the domain decisions the
  brief asked for. This is the pass DEPTH above is written about. It is
  also the largest by far, and one agent writing every capability in turn is
  what makes a pass slow. Where a CONCURRENCY limit is stated for you below,
  SHARE THE CAPABILITIES OUT: give each BACKEND agent its own set of
  capabilities (a capability's handler under app/actions/ and its tests
  belong to exactly one agent), and keep for yourself the files they all
  touch (the entity schema, app/formulas.py, the definition rows) so two
  agents never write the same file. Name the set in the progress log
  (``STEP n [BACKEND 2 of 4: <capability ids>]: ...``). Where no limit is
  stated for you, start no agents: write the capabilities yourself.
- FRONTEND: the console shell at app/static/index.html is the Factory's and
  is already present when you start -- it reads /v1/capabilities at load and
  builds a route per declared capability, so it drives whatever the product
  ships. Do not author or edit it (it is a Factory-owned file). Customise ON
  TOP: your frontend/ modules add the operator surfaces this brief asks for,
  built on the shipped console and the block ui_schema, not beside them.
- DEVOPS: a DevOps team receives this and must deploy it without you. The
  Dockerfile is Factory-rendered and already builds every asset the app
  serves; the healthcheck answers before traffic, migrations run on boot, and
  README says how to run it and what to set. Build the image yourself and
  start it before you believe any of that.
- SECURITY: go back over what the other four passes wrote and attack it.
  Authz on every route that touches tenant data, not just authn. No secret
  in the image, the logs, or an error body. Every external input validated
  at the edge. Any egress on a URL a caller controls is checked against a
  private-address guard. Write down what you tried, including what held.
CONCURRENCY: run at most {specialist_workers} specialist agents at once.
That number is this instance's agent-child budget, not a style preference —
exceeding it spends memory the factory has already admitted other builds
against, and taking the box down mid-build costs those customers their
builds as well as your pass. Within that budget, parallelise freely:
INFRA and BACKEND touch mostly separate trees, and the BACKEND agents each
hold their own capabilities. Spend the budget there first: with N slots,
INFRA takes one and the BACKEND sets take the rest; with one slot only, it
goes to a BACKEND set and INFRA is yours.
Two orderings are not negotiable whatever the budget allows: DEVOPS
packages what the other three wrote, and SECURITY reviews it. Both need a
tree that has stopped moving, so run them last and in that order. You have
the wall — use the time the parallelism buys you to go deeper, not to
finish early.
BRIEFING AN AGENT (an agent you start sees none of this prompt and none of
your work so far -- only what you hand it):
- Start every agent of a round in the same step and in the background. Do
  not use a call that returns only when the agent has finished, and do not
  start one, wait for it and then start the next: that is the serial pass
  with extra steps.
- DO NOT WAIT AND DO NOT SIT IDLE. The moment the agents are started, do
  your own work: the files they all touch, the UI wiring and the
  integration between capabilities (the UI section says how). A pass in
  which you started agents and then did nothing until they returned is a
  wasted wall.
- Hand each one a brief it can finish alone: its hat, or its capability
  ids; the files it owns and the files it must not touch (yours, the other
  agents', and every Factory-owned file listed above); the contracts it
  writes to (the OUTPUT, PERSISTENCE, TENANCY, AUTHORITY and MONEY sections,
  copied into its brief, not referred to); the command it runs to check
  itself before it reports (``python scripts/factory_checks.py``); and what
  it reports back (files written, tests added, anything it could not do).
- When they return, read what each one wrote before you build on it and run
  the self-check yourself: an agent's "done" is a claim, not a result.

PROGRESS LOG (the operator watches this file live):
After EVERY completed step — before starting the next — append exactly
one line to docs/writer_progress.log in this format:

    STEP <n>: <one-line summary of what you just did>

Start at STEP 1 and number strictly upward. The factory streams this file
to the build monitor; a silent pass looks like a hang, so update it even
for small steps (files written, models emitted, tests added).

A zero-artifact pass is refused (writer_no_output).

AUTHORSHIP MARKER (mandatory — the factory's disk-level artifact gate
counts it): every action handler you author sets this module-level
assignment, directly under its imports:

    AUTHORED_BY = "codewhale exec"
"""


_RESUME_PREFACE = """RESUME -- READ THIS FIRST.
A previous pass of yours on THIS checkout was interrupted: the factory
restarted underneath you. Your files are still here. Do NOT start over.
1. Read docs/writer_progress.log -- it is your own record of the steps done.
2. Check what is actually on disk against it (a step may have been cut off
   mid-write: verify the last file you were writing parses).
3. Continue from the first step that is not done, and keep numbering STEP
   lines upward from the last number in the log.
Everything below is the original brief, unchanged.

"""


#: Where the SPECIALISTS block starts and where the section after it starts:
#: the block is ONE text, rendered whole into a single writer's prompt or cut
#: out of it when the Factory runs the specialists itself (F-S2c).
SPECIALISTS_HEAD = "SPECIALISTS (five of them"
_AFTER_SPECIALISTS = "PROGRESS LOG (the operator watches"
#: The writer session's own hat when the Factory dispatches the others.
WRITER_SPECIALIST = "BACKEND"


def specialist_scopes() -> Dict[str, str]:
    """``{NAME: scope text}`` for each ``- NAME:`` hat in the SPECIALISTS
    block, read from the template itself -- one source for the single-writer
    prompt and for each Factory-dispatched specialist session."""
    start = _TEMPLATE.index(SPECIALISTS_HEAD)
    block = _TEMPLATE[start : _TEMPLATE.index(_AFTER_SPECIALISTS, start)]
    scopes: Dict[str, List[str]] = {}
    current: Optional[str] = None
    for line in block.splitlines():
        head, sep, rest = line[2:].partition(":")
        if line.startswith("- ") and sep and head.isupper() and head.isalpha():
            current = head
            scopes[current] = [rest.strip()]
        elif current is not None and line.startswith("  "):
            scopes[current].append(line.strip())
        else:
            current = None
    return {name: " ".join(lines) for name, lines in scopes.items()}


def _fanout_scope_section(dispatched: Sequence[str]) -> str:
    """What replaces the SPECIALISTS block when the Factory runs the other
    hats as their own sessions: this session's own hat, and who does the rest."""
    others = ", ".join(dispatched)
    return (
        f"YOUR SCOPE: {WRITER_SPECIALIST} (the Factory runs {others} as their "
        "own sessions -- do not do their work, and do not start agents for it):\n"
        f"{specialist_scopes()[WRITER_SPECIALIST]}\n\n"
    )


def _cut_specialists_block(body: str, dispatched: Sequence[str]) -> str:
    """``body`` with its SPECIALISTS block replaced by the fan-out scope."""
    start = body.index(SPECIALISTS_HEAD)
    end = body.index(_AFTER_SPECIALISTS, start)
    return body[:start] + _fanout_scope_section(dispatched) + body[end:]


def _factory_owned_lines() -> str:
    """The declared list (factory_owned.factory_owned_paths), one per line."""
    from app.factory.build.factory_owned import factory_owned_paths

    return "\n".join(f"- {rel}" for rel in factory_owned_paths())


def _substrate_lines() -> str:
    """The files the Factory backfills (data_lifecycle.platform_substrate),
    one per line: the prompt names exactly what the backfill writes."""
    from app.factory.build.data_lifecycle import platform_substrate

    return "\n".join(f"- {rel}" for rel, _ in platform_substrate())


def _build_context_section(runtime_paths: Sequence[str]) -> str:
    """What the image must carry that this checkout does not show.

    Built only from the paths handed in (the product's locked paths), grouped
    by their top-level directory -- the unit a COPY line carries. No path, no
    section."""
    roots: Dict[str, List[str]] = {}
    for raw in runtime_paths or ():
        rel = str(raw or "").replace("\\", "/").strip("/")
        if not rel:
            continue
        roots.setdefault(rel.split("/", 1)[0], []).append(rel)
    if not roots:
        return ""
    lines = [
        "BUILD CONTEXT -- the Dockerfile is built from the PRODUCT tree, not from",
        "this checkout alone. Your pass is merged over the product the Factory has",
        "already assembled, and the image is built from the merged tree. The app",
        "loads the paths below at runtime. They are already in the product tree,",
        "sealed -- never create, edit or delete them -- and they are",
        "not in this checkout: their absence here is not absence from the build.",
        "The Factory renders the Dockerfile (COPY . .) and .dockerignore so the",
        "image carries them; you never author either one. The writer gate lays",
        "the image out from the merged tree and refuses one that cannot load them.",
    ]
    for root in sorted(roots):
        lines.append(f"- {root}/")
        lines.extend(f"    {rel}" for rel in sorted(set(roots[root])))
    return "\n".join(lines) + "\n\n"


def _locked_blocks_section(locked_blocks: Mapping[str, Sequence[str]]) -> str:
    """Where each locked block loads from, and the rule the WRITER gate holds.

    Built only from the entries handed in (``{block id: module files under its
    locked path}``, read off the product's lock); no entry, no section."""
    rows = []
    for bid in sorted(locked_blocks or {}):
        files = sorted({str(f or "").replace("\\", "/").strip("/") for f in locked_blocks[bid] or ()} - {""})
        if bid and files:
            rows.append(f"- {bid}: " + ", ".join(files))
    if not rows:
        return ""
    lines = [
        "LOCKED BLOCKS -- blocks.lock.json pins each block below to one path in the",
        "product tree. The app's block loader (app.dispatch.load_block) must load",
        "each one from the file(s) listed for it, and from nowhere else: not from a",
        "package that file itself imports, not from a copy or a re-implementation",
        "under app/, not from whatever your checkout happens to show.",
        "A locked block absent from its path is an error raised at start-up,",
        "never a fallback. The writer gate imports the app inside the image and",
        "refuses any locked block whose load did not read its locked path. This",
        "holds on every pass, including a rework for another finding.",
        *rows,
    ]
    return "\n".join(lines) + "\n\n"


def _rework_findings_section(findings: Sequence[str]) -> str:
    """The previous pass's findings, carried into a rework round.

    The incremental-rework seed already left the committed product in the
    staging tree, so a rework is a patch-in-place pass -- but the agent only
    knows that if the prompt names what failed. No findings, no section
    (a first pass has none)."""
    rows = [str(f).strip() for f in findings or () if str(f).strip()]
    if not rows:
        return ""
    lines = [
        "REWORK FINDINGS -- a previous pass of yours was graded and these findings",
        "were returned. This checkout already carries that pass's work; it is NOT",
        "a blank slate. Do not rebuild the platform from scratch. Keep every",
        "file and capability not named below exactly as it is, and fix only",
        "what these name:",
    ]
    lines.extend(f"- {row}" for row in rows)
    return "\n".join(lines) + "\n"


def render_writer_prompt(
    blueprint: Any,
    *,
    brief: str = "",
    version: str = PROMPT_VERSION,
    resume: bool = False,
    specialist_workers: int = 1,
    runtime_paths: Sequence[str] = (),
    locked_blocks: Optional[Mapping[str, Sequence[str]]] = None,
    kernel_index: Sequence[Mapping[str, Any]] = (),
    store_index: Sequence[Mapping[str, Any]] = (),
    store_sha: Optional[str] = None,
    findings: Sequence[str] = (),
    dispatched_specialists: Sequence[str] = (),
    done_section: str = "",
    ui_checks: str = "",
    run_memory: str = "",
) -> str:
    """Fill the template from the brief. Deterministic by construction.

    ``done_section`` (resume only): the ALREADY DONE block the caller read
    off the kept checkout (``writer_continuation.render_done_section``) --
    the steps the interrupted pass reported and the files on disk -- so the
    resumed pass finishes only what is left.

    ``dispatched_specialists`` (F-S2c): the hats the Factory runs as their
    own sessions. When non-empty the SPECIALISTS block is dropped and this
    session is told its own scope instead.

    ``specialist_workers`` is how many specialist agents the writer may run
    at once. It is a property of the BOX, so the caller reads it from the
    worker budget and passes it in -- rendering stays a pure function of its
    arguments, and the template never hardcodes a number that would be wrong
    on the next plan.

    ``runtime_paths`` are the paths the app's loader reads at runtime, read
    by the caller off the product tree (image_sufficiency.runtime_paths) --
    the writer's checkout may not show them, and the image must carry them.

    ``locked_blocks`` are the module files under each locked block's path
    (image_sufficiency.locked_entries), read the same way: what the app's
    loader must load each locked block from.

    ``kernel_index`` / ``store_index`` / ``store_sha`` are read by the caller
    (kernel definition_index(), formula_resolution.store_coverage_index(),
    store_pin) and rendered as FORMULA SOURCES in resolution order.

    ``ui_checks`` is the UI plan the grader will run, in words
    (``ui_grader.plan_for_writer``), read by the caller so the writer is told
    every check it is graded on before its first round.

    ``run_memory`` is the registry's already validated, relevance-filtered and
    byte-bounded view. Rendering does not read ambient state or alter it.

    ``findings`` are the work list a rework round was handed (grader / gate
    findings); when non-empty they render as REWORK FINDINGS telling the
    agent to patch in place and fix only those. A first pass passes none.

    Brief/summary text is inserted verbatim: str.format interprets braces
    only in the template, never in values, so user/model content passes
    through untouched.
    """
    product_id = getattr(blueprint, "product_id", "") or ""
    product_name = getattr(blueprint, "product_name", "") or ""
    vertical = getattr(blueprint, "vertical", "") or ""
    summary = getattr(blueprint, "summary", "") or ""
    body = _TEMPLATE.format(
        product_id=product_id,
        product_name=product_name,
        vertical=vertical,
        summary=summary,
        brief=(brief or "").strip(),
        # The owner's alert line, from the one place the brief compiler
        # renders it from, with the agent's name shown as <name>.
        take_over_alert=TAKE_OVER_ALERT.format(agent_name="<name>"),
        rework_findings=_rework_findings_section(findings),
        run_memory=str(run_memory or ""),
        ui_checks=str(ui_checks or ""),
        specialist_workers=max(1, int(specialist_workers or 1)),
        factory_owned=_factory_owned_lines(),
        substrate_files=_substrate_lines(),
        build_context=_build_context_section(runtime_paths),
        locked_blocks=_locked_blocks_section(locked_blocks or {}),
        # The Store gate's own checklist, rendered from the file the gate
        # grades against. The agent used to be judged on thirteen checks it
        # was never shown, and discovered them one rework round at a time.
        acceptance_floor=render_acceptance_floor(blueprint),
        # The money rule, rendered from money_contract's one table -- the
        # same table the C-BRIEF lines and the gate's findings come from.
        money_rules=money_prompt_section(),
        # K-F7: what already exists, in the order the ruling resolves it.
        formula_sources=render_resolution_section(kernel_index, store_index, store_sha),
    )
    if dispatched_specialists:
        body = _cut_specialists_block(body, dispatched_specialists)
    if resume:
        body = _RESUME_PREFACE + str(done_section or "") + body
    return f"<!-- {version} -->\n" + body


#: The build-state key holding what the writer was actually told, recorded at
#: dispatch on every writer path (FG-4). The grader reads it through
#: :func:`dispatched_writer_inputs` and nothing else.
DISPATCH_STATE_KEY = "writer_dispatch"


class DispatchRecordMissing(LookupError):
    """No writer dispatch was recorded for this build: an error about the run."""


def record_writer_dispatch(state: Dict[str, Any], *, supplied: str, brief: str, prompt: str) -> None:
    """Record, at dispatch, the user-supplied brief, the brief section the
    writer was handed and the full prompt it was given."""
    state[DISPATCH_STATE_KEY] = {"supplied": str(supplied or ""), "brief": str(brief or ""), "prompt": str(prompt or "")}


def dispatched_writer_inputs(state: Mapping[str, Any]) -> Dict[str, str]:
    """The recorded dispatch. A missing or empty record raises
    :class:`DispatchRecordMissing` -- never a reconstructed fallback."""
    record = state.get(DISPATCH_STATE_KEY)
    if not isinstance(record, Mapping) or not str(record.get("prompt") or "").strip():
        raise DispatchRecordMissing(
            "no writer dispatch was recorded for this build: the grader cannot read what the writer was told"
        )
    return {key: str(record.get(key) or "") for key in ("supplied", "brief", "prompt")}


#: The build-state key holding the provider and model the writer's run
#: actually reported in its receipt (WK-1). The grader's independence check
#: reads this record, never the writer's configured identity: a configured
#: model is a declaration, the receipt is what ran.
WRITER_RUN_STATE_KEY = "writer_run"


def record_writer_run(state: Dict[str, Any], *, provider: str, model: str) -> None:
    """Record the provider and model the writer's run receipt reported, as
    reported (an empty value stays empty; the grader refuses it)."""
    state[WRITER_RUN_STATE_KEY] = {"provider": str(provider or "").strip(), "model": str(model or "").strip()}


# Only the CodeWhale writer path clears and records this key. The other
# writer paths (compiled-brief dispatch, deterministic template) neither
# clear nor record it: a pass they run leaves the record as it stood, and a
# build only they wrote has none, which the grader refuses (WK-1a).
def clear_writer_run(state: Dict[str, Any]) -> None:
    """Drop the recorded writer run before a writer pass is launched.

    A pass that fails before its receipt is read must not leave the earlier
    pass's record standing as the identity the grader checks: with no record
    the grader refuses the build (WK-1), it never grades a stale one.
    """
    state.pop(WRITER_RUN_STATE_KEY, None)
