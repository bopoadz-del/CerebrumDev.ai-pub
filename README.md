# CerebrumDev.ai: the Factory

The Factory turns a chat about a business platform into a generated code
repository. It is a FastAPI backend (`backend/`) and a React + Vite frontend
(`frontend/`), deployed on AWS.

**Status: live and still being built, checked on 1 January 2027 at commit
`d31dc95`.** There are two build engines in the code. The new nine-step engine
has finished several products since 24 December 2026. Details are in
[Status](#status).

## The five build stages (older engine)

These are the stages of the older engine, the "role runner". It runs when
`FACTORY_BUILD_ENGINE` is unset or `runner`. The newer engine has nine steps,
listed under [The nine-step engine](#the-nine-step-engine).

The names are the ones the build screen shows; they come from one table,
`frontend/src/stepNames.json`. The build record keeps each stage's role id
(shown in brackets) unchanged.

Before the first stage, when the build is set up, the capability planner
decides per capability whether a Store block is reused or the code is
generated (`CapabilityPlanner` in `backend/app/factory/planner.py`, called by
`RoleRunner` in `backend/app/factory/build/runner.py`). Then the stages run in
this order:

1. **Collector** (`COLLECTOR`): resolves each planned capability to the Store
   blocks that back it and names every capability no block backs. It writes
   nothing. `run_collector` in `backend/app/factory/build/roles_handlers.py`.
2. **Researcher** (`CLONER`): copies each reused block's source into the
   workspace and then writes the coder brief (docs/coder_brief.md in the
   workspace) from the blueprint and the planner's plan. It writes the brief
   only when the plan reuses at least one block: a plan that reuses none ends
   the stage at "no blocks to vendor", with no brief (`run_cloner` in
   `backend/app/factory/build/roles_handlers.py`; the brief is
   `ensure_coder_brief` in `backend/app/factory/build/domain_handoff.py`).
3. **Workers** (`WRITER`): the coding stage that writes what the Store does
   not have (`run_writer` in `backend/app/factory/build/roles_handlers.py`).
   The headless CodeWhale worker was moved to the new engine
   (`app.factory.flow.codewhale_worker`); with `FACTORY_CODEWHALE_WRITER=1`
   the old `run_writer` refuses to run. Without it, this stage compiles the
   brief itself (`compile_brief_from_ctx` in
   `backend/app/factory/build/brief_compiler.py`) and the architect writes
   the brief's narrative, off by default (`attach_narrative` in
   `backend/app/factory/build/architect.py`).
4. **Tester** (`TESTER`): writes the code-phase test suite, which its gate
   then runs. It is not an LLM role (`run_tester` in
   `backend/app/factory/build/roles_handlers.py`; the gate is
   `gate_tester_contract` in `backend/app/factory/build/gates.py`).
5. **Store Manager** (`STORE_MANAGER`): records what the build took from the
   Store (`run_store_manager` in
   `backend/app/factory/build/roles_handlers.py`).

A third value, `FACTORY_BUILD_ENGINE=template`, selects the oldest path, the
template generator (`ProductGenerator` in `backend/app/factory/generator.py`).

## The nine-step engine

Code: `backend/app/factory/flow/`. It is selected with
`FACTORY_BUILD_ENGINE=flow`. It never falls back to the older engine.

| Step | Name on screen | What it does | Main module in `flow/` |
| --- | --- | --- | --- |
| 1 | Chat | The user picks a build level (prototype, pilot or production), answers that level's questions and approves the brief. | `chat.py`, `chat_brief.py` |
| 2 | Architect | A model drafts the capabilities and suggests Store blocks for them. | `architect_draft.py`, `architect_order.py` |
| 3 | Collector | Copies the suggested blocks the Store has into the product and writes the build brief. | `collector.py`, `brief_compiler.py` |
| 4 | Work plan | The Writer model plans the files and routes. No product code yet. | `work_plan.py` |
| 5 | Plan review | The Architect model reviews the plan and sends it back with what is missing, over at most three rounds. A plan it passes is read once more for faults in the plan itself, which can add one round. A plan that is not approved ends the run. | `plan_review.py` |
| 6 | QA brief | The Architect checks the technical part of the plan once, within a time limit, and the plan is locked. Then it writes the grading list and the user stories. Code generates the test module from the plan and seals it outside the Writer's folder. By default this runs beside the first round of step 7. | `plan_audit.py`, `beside_build.py`, `qa_brief.py`, `qa_gen.py`, `qa_story.py` |
| 7 | Build | The CodeWhale command-line coding agent writes the product and describes its main work as a short walk through the pages. Code starts the product, does that walk in a real browser and gives the Writer one look at what went wrong. | `build_round.py`, `codewhale_worker.py`, `page_walk.py` |
| 8 | Testing | The generated tests run in-process and a Grader model judges the grading list. When a test or story fails, the Architect says whether the product or the Factory's own test is at fault; the Factory's faults are corrected and not charged to the product. Unless `FACTORY_FLOW_INSPECTION` is switched off, a model also uses the running product as its users would. A failed round goes back to step 7. After two failed rounds the build is held (`held_qa`) until the user goes on. | `qa_round.py`, `qa_tester.py`, `grader.py`, `red_sorting.py`, `fault_sorting.py`, `inspection.py` |
| 9 | Store gate | Four checks: test receipts, copied blocks unchanged, Store recommendations (never blocks), environment items. All pass: `store_green`. | `store_gate.py` |

Only a `store_green` product can be downloaded as finished. A run that ended
without it can be downloaded as a copy marked not passed. When
`CEREBRUM_BUILDS_GITHUB_TOKEN` is set, each build is also saved to its own
branch of the public builds repository (`backend/app/factory/flow_package.py`).
Stop and Try again work from the build screen; Try again keeps the finished
steps, and also goes on after a step's own verdict ended the build.

A finished pilot or production product is given one of three labels: "pilot
ready", "pilot ready, except:" with a list, or "not pilot ready" with the rules
about people, money or data that nobody tried. The label and its list are on
the build screen, in the saved branch's commit message and in `PILOT-READY.md`
in the download. The owner can accept an untried rule on the build screen. The
conditions are data: `backend/app/factory/flow/standards/pilot_ready.json`.

The build levels, their questions and limits are data:
`backend/app/factory/flow/standards/build_levels.json`. Only the production
level lets the chat read uploaded documents.

## Status

Checked on 1 January 2027, about 15:00 UTC, at commit `d31dc95`, which is of the
same day. `master` changes several times a day, so newer commits may have
changed what is written here.

**Deployment.** Live addresses: Factory Floor `https://www.cerebrum-dev.com`
and `https://cerebrum-dev.com`; API `https://api.cerebrum-dev.com`. The
newest finished backend deploy ended with the ECS rollout COMPLETED on
1 January 2027. The commits after it, `d31dc95` included, were not deployed at
the time of checking: their test runs were still running or cancelled. The
live addresses themselves were not opened in this check.

**CI.** `ci.yml` runs on pull requests only, and runs only the tests a change
can affect. The full backend suite runs on `master` (`cim-map-baseline.yml`),
one run at a time. When merges come close together, GitHub cancels the waiting
runs in between and tests only the newest commit, which holds the others. A
cancelled test run also shows a red deploy for that commit; nothing was
deployed then. The last full run that finished before this check was green
(1 January 2027). The Gate replay workflow, which is not a required check and
runs only when certain build files change, was red on its newest runs, the
last on 27 December 2026.

**Post-deploy smoke.** This workflow shows green after every deploy, but it
runs the live checks only when the merged commit message carries
`[ready-for-cycle]`, the deploy was dispatched with its `cycle` option, or the
workflow is started by hand. Otherwise every live job is skipped. On the runs
looked at, from 19 October 2026 to 1 January 2027, the live checks were
skipped. A green smoke run is therefore not proof that the live service works.

**Which engine is live.** The code default is the older engine. The live value
of `FACTORY_BUILD_ENGINE` is a server setting that is not recorded in this
repository. The public builds repository (`cerebrum-builds-pub`) holds the
branches that the nine-step engine's own save step has written since
24 December 2026. Some of them say "passed all its steps", others "not
finished". The finished ones saved from 30 December 2026 to 1 January 2027 all
carry the label "not pilot ready" and "not inspected". Of the two finished
before that, one had a green CI run of its own in that repository and one a red
one. The later ones have no CI run there.

### What works, and what shows it

- Accounts, sessions and the rule that a user reaches only their own sessions:
  `backend/tests/test_session_ownership.py`.
- The nine steps as one chain, including Stop, Try again, a held build and the
  Store gate: `backend/tests/factory/flow/`. These tests use scripted model
  replies, not live models.
- The older engine and the template generator: `backend/tests/factory/`.
- Build screen, level picker and phone layout: `frontend/src/__tests__/` and
  the mocked Playwright specs in `frontend/e2e/`.
- The block lock still matches the pinned Store: `store-parity.yml`, scheduled
  every six hours, last run green on 1 January 2027.

### Not working yet, switched off, or not proven

- **Using the running product in step 8 depends on a setting,
  `FACTORY_FLOW_INSPECTION`.** With it on, a model uses the running product as
  its users would before the product may pass. With it off, step 8 tests
  in-process only. Since commit `d31dc95` the code has it on unless it is
  switched off; the live value is not recorded here. No finished product saved up to
  1 January 2027 was inspected in this way. An admin can also start one
  inspection of a finished build by hand
  (`/v1/admin/inspection/{session_id}`).
- **The walk at the end of step 7 is not a gate.** What it still finds after
  the Writer's second look is a note for the user, and when the Factory cannot
  do the walk, the build goes on without it.
- **No step builds the product's Docker image or runs the product on
  PostgreSQL.** The Store gate compares the Dockerfile's command with the
  start command and reads the in-process start from step 8.
- **The level checks are not run on products.**
  `flow/standards/level_checks.json` lists what each level owes. It is used to
  brief the Writer, to review the plan, to tell an inspection what to try and
  to write the label. Nothing in the
  app calls the code that measures a running product (`run_checks` in
  `flow/level_checks.py`), and many entries have no runner yet.
- **Off by default, each behind a setting:** Resident Engineer
  (`RESIDENT_ENGINEER_ENABLED`), change-request intake
  (`CHANGE_REQUEST_INTAKE_ENABLED`), workbench / Build Mode
  (`BUILD_MODE_ENABLED`, `KIMI_WORKBENCH_ENABLED`), billing enforcement
  (`BILLING_ENFORCEMENT`), refusing unverified email accounts
  (`ACCOUNTS_REQUIRE_VERIFIED_EMAIL`).
- **Stripe** checkout, portal and webhook are written. Without
  `STRIPE_SECRET_KEY`, `STRIPE_PRICE_ID` and `STRIPE_WEBHOOK_SECRET` the API
  answers `503 stripe_not_configured`. Whether they are set on the live service
  was not checked.
- **Frontend error reporting** needs `VITE_SENTRY_DSN` at build time. The AWS
  frontend workflow does not pass it.
- **The Google Drive routes in the generated-product kernel**
  (`backend/app/cerebrum_product_kernel/ingestion/`) answer 501. The Factory's
  own Drive connector (`backend/app/routers/factory_drive.py`) is separate code
  and is implemented.
- **Writing back to the Store** (publish, version, deprecate) is not built.
  `python -m app.factory.cli store` only reads and prints.
- **The live pilot workflow** (`pilot-live.yml`, started by hand) last ran on
  19 November 2026 and failed. It has not been run since the nine-step engine
  was connected.

More detail, some of it older than this page:
[KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md) and
[KNOWN_INCOMPLETE.md](KNOWN_INCOMPLETE.md).

## Run it locally

CI uses Python 3.11.

```bash
# backend, port 8000 (Vite proxies /v1 there)
cd backend
python3 -m venv venv
./venv/bin/pip install -r requirements.txt -r requirements-dev.txt
ALLOW_ANONYMOUS_DEV=1 ENV=dev ./venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
# GET /health, GET /ready, GET /version

# frontend, in a second terminal
cd frontend
npm install
npm run dev -- --host
# open http://127.0.0.1:5173
```

`docker-compose.yml` is a development setup and maps the backend to host port
8001 instead of 8000. The root `Dockerfile` is the production image; its build
needs a Store checkout in `store-blocks/`, which `deploy-aws.yml` puts there.

Builds need a Store checkout. Set `CEREBRUM_BLOCKS_ROOT` (or
`CEREBRUM_BLOCKS_PATH`) to a Cerebrum-Blocks checkout at the commit in
`store.pin`, or keep one beside this repository as `../Cerebrum-Blocks`. With
neither, the Factory tries to clone the pinned commit from
`CEREBRUM_BLOCKS_REPO`.

To run the nine-step engine, also set `FACTORY_BUILD_ENGINE=flow`, give the
architect, writer and grader roles a model (below), and have the `codewhale`
command installed; the version the image uses is in the `Dockerfile`. If that
puts keys of two providers in the environment, also set `LLM_PROVIDER`.

Do not set `VITE_API_KEY`; CI refuses it in `frontend/src`.

## Running the tests

```bash
cd backend && ENV=test ./venv/bin/python -m pytest
cd backend && ENV=test ./venv/bin/python -m pytest tests/factory/flow   # nine-step engine only
cd frontend && npm test && npm run lint && npm run build
cd frontend && npm run e2e:mocked   # Playwright, no live API
```

- `requirements-dev.txt` is needed. It brings `pgvector`, which some kit models
  import.
- **A key in `backend/.env` changes the results.** `backend/app/main.py` loads
  that file, so with a model key present the older engine's coder really calls
  the model and writes different code than in CI. If a test fails only on your
  machine, run it with `FACTORY_CODER_ENABLED=0`. No test needs a model key.
- Model output differs between runs. Rebuilding gives identical files only with
  the coder off; `backend/tests/factory/test_generate_regenerate.py` checks
  exactly that.

`scripts/post_deploy_smoke.py` checks a deployed backend. With
`SMOKE_GATE_TOKEN` or a smoke account it starts real builds, which cost model
calls; without them it reads only health, readiness and version.

## Configuration

Names only. Values are server settings and are never stored here.

| Purpose | Settings |
| --- | --- |
| Engine | `FACTORY_BUILD_ENGINE` (`runner`, `flow`, `template`), `FACTORY_FLOW_TIMEOUT_S`, `FACTORY_FLOW_AUDIT_S` (0: no plan audit, and step 6 runs before step 7), `FACTORY_FLOW_INSPECTION` (step 8 also uses the running product), `FACTORY_WORKER_PROFILE` |
| Models per role, nine-step engine | `FLOW_ARCHITECT_LLM_*`, `FLOW_WRITER_LLM_*`, `FLOW_GRADER_LLM_*`, each with `PROVIDER`, `BASE_URL`, `MODEL`, `API_KEY` |
| Shared model settings | `LLM_PROVIDER`, `CEREBRUM_CHAT_LLM_*`, `CEREBRUM_FACTORY_LLM_*`, `CEREBRUM_GRADER_LLM_*`, `CEREBRUM_LLM_*`, `ANTHROPIC_API_KEY` |
| Coding agent | `CODEWHALE_API_KEY`, `DEEPSEEK_API_KEY` |
| Repositories | `CEREBRUM_BLOCKS_ROOT`, `CEREBRUM_BLOCKS_REPO`, `FACTORY_STORE_REPO`, `FACTORY_BUILDS_REPO`, `FACTORY_SELF_REPO`, `CEREBRUM_BUILDS_REPO`, `CEREBRUM_BUILDS_GITHUB_TOKEN` |
| Data | `ACCOUNTS_DATABASE_URL` (Postgres; SQLite when unset), `REDIS_URL`, `STORAGE_PATH`, `DATA_ENCRYPTION_KEY` |
| Access | `CEREBRUM_DEV_API_KEY` (master key), `CORS_ALLOW_ORIGINS`, `FRONTEND_URL` |
| Mail | `RESEND_API_KEY`, or `SMTP_HOST`, `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM` |
| Trial | `TRIAL_DAYS` (default 3), `TRIAL_LIMITS_ENFORCED` (the trial quotas apply unless this is `0`, with or without Stripe) |
| Errors | `SENTRY_DSN`; frontend `VITE_SENTRY_DSN` at build time |

How a model is chosen (`backend/app/core/llm_config.py`):

- `LLM_PROVIDER` accepts `deepseek`, `cursor` and `claude` (also written
  `anthropic`). Any other name stops the backend at start.
- With `LLM_PROVIDER` unset, the provider is the one whose key is present. Keys
  for two providers are an error; a second key never moves the traffic by
  itself.
- `cursor` is only a name here. Chat and drafting still use the
  `CEREBRUM_CHAT_LLM_*` endpoint, because Cursor keys are not chat keys.
- When the `FLOW_*` settings are missing, the nine-step engine fills them in:
  the chat and architect from the factory slot, the writer from the chat slot,
  the grader from `CEREBRUM_GRADER_LLM_*` and then the Claude settings. A role with no model is refused by name.

Left over from a retired model provider, which is no longer a valid provider:

- `docs/factory/KIMI_ENV_SETUP.md`
- `scripts/setup_kimi_env.sh`
- `scripts/setup_kimi_code_env.sh`
- `KIMI_CODE_CLI`, still read as an old name for `FACTORY_CODE_CLI`
- the retired provider names `kimi` and `moonshot`, which are refused

PDF reading uses pypdf. The optional `marker-pdf` parser is for local use only:
install `backend/requirements-marker.txt` to get it. It is not in the
production image.

Accounts migrations run at container start. By hand:
`cd backend && ./venv/bin/alembic upgrade head`.

## Blocks and the Store pin

The Factory reuses code blocks from the Cerebrum-Blocks Store. `store.pin`
holds the one Store commit it builds from, and `blocks.lock.json` holds the
hashes. In the older engine an unlocked or changed block stops the build. The
nine-step engine compares every copied block with the Store at its last step.

Move the pin only on purpose. This changes the pin and the lock together:

```bash
cd backend
PYTHONPATH=. python3 -m app.factory.cli bump-store <40-hex Store commit> \
  --blocks-root "$CEREBRUM_BLOCKS_ROOT"
```

See [docs/factory/BLOCKS_LOCK.md](docs/factory/BLOCKS_LOCK.md).

The older engine also holds a product to the checks in
[acceptance_floor.v2.json](backend/app/factory/acceptance_floor.v2.json).
Scores of older builds are in [STORE_REGRADE_P.md](STORE_REGRADE_P.md).

## Deployment

Every push to `master` runs `deploy-aws.yml`, also when only documentation
changed. It first waits for the full test run of the same commit
(`scripts/tested_before_deploy.py`) and deploys nothing unless that run passed.
Then it copies the pinned Store into the image, builds and pushes it, rolls the
ECS service `cerebrumdev-backend` (cluster `cerebrum`) and waits for the
rollout to complete. A deploy started by hand does not wait for the tests. A
rollout replaces the running server: a nine-step build that was running is
marked `interrupted`, and Try again picks it up. A change under `frontend/`
also runs `deploy-aws-frontend.yml`, which starts the frontend rollout and does
not wait for it. The backend task size is declared in
`infra/backend_task.json`. `render.yaml` belongs to an earlier host and is not
applied.

## Repository layout

- `backend/app/routers/`: the HTTP API (accounts, sessions, chat, uploads,
  product, nine-step builds, billing, Drive, admin)
- `backend/app/factory/flow/`: the nine-step engine;
  `backend/app/factory/flow_adapter.py` connects it to the API
- `backend/app/factory/build/`: the older engine
- `backend/app/core/`: auth, accounts, billing, model settings, backups, limits
- `backend/app/resident_engineer/`, `backend/app/change_requests/`,
  `backend/app/workbench/`: the switched-off features named above
- `backend/app/domain_compiler/`: a separate command-line tool, not used by
  builds
- `backend/alembic/`: accounts database migrations
- `backend/tests/`: backend tests
- `frontend/src/`: the Factory Floor screens
- `blueprints/`: example blueprints
- `build/pilot_workspace/`, `build/stages/`: generated output kept as evidence
- `docs/`: designs, audits and reports, mostly dated records
- `scripts/`: CI gates and operations scripts

Rules for contributors are in [AGENTS.md](AGENTS.md) and [GATES.md](GATES.md).

## Related repositories

- **Cerebrum-Blocks** (the Store; `Cerebrum-Blocks-pub` in
  `infra/backend_task.json`): where the blocks come from.
- **cerebrum-builds-pub**: where each build is saved on its own branch.
- **The Fork**: the platform the Store's generic blocks were first extracted
  from (`docs/UNIVERSAL_KERNEL.md`). It is not a Factory product.

## Licence

MIT. See [LICENSE](LICENSE).
