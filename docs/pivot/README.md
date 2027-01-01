# The CLI pivot (September 2026): a record, not a guide

**Replaced.** Checked on 1 January 2027 at commit `5a2255a`.

In September 2026 the Factory's coding stage was moved to Cursor Background
Agents that wrote onto branches of a separate builds repository. That path has
been removed: `run_cli_pivot`, `launch_executor` and `writer_uses_cli_pivot` are no
longer defined in `backend/app/`; only comments there still name them. Setting a Cursor key no longer starts a coding
agent. The headless CodeWhale worker replaced it
(`backend/app/factory/flow/codewhale_worker.py`); see the main
[README](../../README.md) for both build engines.

## What is still in use, by the older build engine

- Product branches are pushed to the builds repository by
  `backend/app/factory/build/builds_push.py`. It needs `CEREBRUM_BUILDS_REPO`
  and `CEREBRUM_BUILDS_GITHUB_TOKEN`.
- After a build ends in `HANDOFF_TO_N3`, the Factory waits for that branch's
  `store-gate` commit status and takes in the result
  (`backend/app/factory/build/n3_store_gate.py`). `HANDOFF_TO_N3` is a note in
  the ledger, not a pass. A missing or red status is never counted as a pass.
- The gate workflow itself lives in the builds repository, not here.
- The checks it scores come from one file,
  `backend/app/factory/acceptance_floor.v2.json`. Every check must pass, except
  those the file marks as advisory. The earlier fixed list of 12 checks is no
  longer the list.
- `POST /v1/sessions/{id}/product/n3-reseed` puts back a lost handoff note and
  takes in the gate result. It does not start a coder.

The nine-step engine does not use this path. It has its own Store gate
(`backend/app/factory/flow/store_gate.py`).

## `ci.yml` in this folder

[`ci.yml`](ci.yml) is a copy of a product CI workflow from that time. It runs
the product's full test suite. Nothing in this repository reads it, and it does
not run here.

One lesson from it still holds: when a copied block imports a package, the
product's `requirements.txt` must declare it. A clean runner fails where a
developer's machine, which already has the package, does not.
