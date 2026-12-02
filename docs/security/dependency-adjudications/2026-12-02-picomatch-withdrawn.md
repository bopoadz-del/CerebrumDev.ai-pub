# 2026-12-02 — picomatch GHSA-fc5q-39xc-vjpf: row removed, advisory withdrawn

**Date:** 2026-12-02 (checked 2026-12-02T01:23Z)
**Decision:** remove the 2026-11-17 `accept_until_expiry` row and its note
(`2026-11-17-picomatch.md`). This is not an extension and not a waiver:
there is no longer an advisory to accept.

## What the source says today

- **Source:** https://github.com/advisories/GHSA-fc5q-39xc-vjpf
  (`gh api advisories/GHSA-fc5q-39xc-vjpf`, read 2026-12-02):
  `withdrawn_at: 2026-11-18T15:38:56Z`, `updated_at: 2026-11-19T16:07:41Z`,
  `first_patched_version: null`, vulnerable range `<= 4.0.7`.
- **npm audit:** `npm audit --json --package-lock-only` in `frontend/` (the
  command `scripts/dep_audit.py` runs) on 2026-12-02 reports 0
  vulnerabilities, with `picomatch` 4.0.7 still in the lockfile. A withdrawn
  advisory is no longer served to the scanner.
- `npm view picomatch version` on 2026-12-02: `4.0.7` (no new release).

## Why the row had to go

The row expired on 2026-12-01. `scripts/dep_audit.py` checks every
registry row on every run, so from 2026-12-02 both dependency-audit jobs
were red on master and on every PR, although the scan itself found
nothing for this id.

## If it comes back

Nothing hides it: with no row, any scan that reports GHSA-fc5q-39xc-vjpf
again fails as an undocumented advisory. Then upgrade picomatch if a
patched release exists, or write a fresh dated note and row.
