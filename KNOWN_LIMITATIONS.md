# Known Limitations — CerebrumDev.ai

Leading with the worst honest number, per house standard.

## The worst number first

**Without an LLM key, every generated blueprint is generic.** The
deterministic architect fallback names the product "Product Platform",
vertical "product", regardless of what the user asked for — verified live in
the 2026-07-29 stranger walk (a request for a retail store platform produced
exactly that). The pipeline works end to end (register → chat → blueprint →
approve → generate → 63 KB zip in 4 API calls), but the quality of the
drafted blueprint depends entirely on a configured LLM. A related number
from the store side applies to every generated product's retrieval:
corpus-blind questions hit a relevant KB entry at 0.25 hit@5
(Cerebrum-Blocks `KNOWN_LIMITATIONS.md`).

## What a product gets from the pinned Store (2ba7431, 25 Dec 2026)

- 150 of the 174 blocks import the Store's `app` package, which is not copied
  into a product; the Writer is told so on the block's line. (In the Store before
  it was 234 of 235.)
- `construction_v2` runs in a product and answers as the Shovel does, and its
  certificate is a fail: it takes figures that make no sense (140 percent of the
  work done, a negative quantity) and answers with success. The product has to
  check them before it calls. The certificate that travels with the copy lists
  this and the other limits.
- The old build engine refuses a product that brings a block whose card declares
  the network. `audit` and `multi_tenant_rbac` now do, and a product drafted
  from a brief gets both.

## Generated products are prototypes

- Output is a working scaffold — real code, tests, Dockerfile, render.yaml,
  product DNA — not a finished production system.
- Third-party connectors in generated products are stubs until the owner
  supplies credentials.
- Deployment is a step the owner runs; nothing deploys automatically.

## Accounts, email, and state

- Without SMTP configured, registration and password reset return their
  verification/reset tokens **in the API response** (labeled `dev_token`
  mode). Honest, but on a public deployment it means unverified accounts
  proceed and tokens are visible to the caller.
- Sessions are JSON files on disk and per-account trial counters live in the
  accounts DB; with the default sqlite backend both are single-instance.
  Use `ACCOUNTS_DATABASE_URL` (Postgres) and Redis for multi-instance.
- Billing enforcement is opt-in (`BILLING_ENFORCEMENT`); until Stripe env
  keys are set, checkout returns `503 stripe_not_configured` (honest, but
  no revenue path).
- The factory runner runs on a background thread and the build ledger is the job record; clients poll `/product/build-status` (see `backend/app/factory/build_jobs.py`). Generation is bounded — the
  coder loop stops at `FACTORY_CODER_BUDGET_S` (default 300 s, remaining
  capabilities ship honest stubs) and every LLM route is burst-throttled per
  account (`LLM_RATE_LIMIT_MAX`/`_WINDOW_S`) — and a shared multi-user job queue beyond the single-process thread remains roadmap.

## Grounding coverage

- The mandatory grounding stage covers chat replies and the steward
  runtime's retrieval responses. It is lexical: invented URLs and uncited
  figures are caught; fluent prose that is wrong without a checkable claim
  is not.
- Blocked answers are withheld with a generic refusal; the full reason lives
  in the audit log, not the user-visible message.

## Workbench

- The Kimi workbench requires an external CLI; its evaluated
  capability, `kimi_workbench_enabled()` (`backend/app/workbench/flags.py`) is flag AND a CLI that answers. `/health` does not currently report it. No deployment today ships the CLI, so the honest value is `false`.
- `KIMI_MOCK` is a mock and is reported as `llm_mock`, never as a
  configured LLM.

## Observability

- Sentry initializes only when `SENTRY_DSN` is set. Prometheus `/metrics`
  is master-key gated (same as `POST /v1/ops/backup`); it is not a public
  scrape. Factory paths that this audit pass touched use `logging`; some
  unused/generated scripts still `print()`.

## Test suite

CI collects the `backend/tests/` tree (`pytest.ini` `testpaths = tests`).
Counts move with the tree — do not treat a snapshot number as a gate.
Factory subset: `python -m pytest tests/factory` from `backend/`.
Playwright mocked specs run as a separate CI job (`frontend/e2e/`).
