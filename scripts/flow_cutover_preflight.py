#!/usr/bin/env python3
"""Cutover preflight: refuse to flip ``FACTORY_BUILD_ENGINE=flow`` while any
legacy (old-engine) build is still mid-build.

A build started under the old engine must finish under the old engine, so the
default is not flipped while one is in flight. This scans the factory outputs
root for old-engine ledgers (``build_ledger.jsonl``) and reports any whose
state is still ``building``/``waiting`` (or whose ledger cannot be read).

    python scripts/flow_cutover_preflight.py [--outputs <root>]

Exits 0 when safe to flip, 1 (listing the blocking workspaces) otherwise.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))


def main(argv: list[str] | None = None) -> int:
    from app.factory.flow_adapter import inflight_legacy_builds

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--outputs",
        default=None,
        help="factory outputs root (default: the app's factory_outputs)",
    )
    args = parser.parse_args(argv)
    if args.outputs:
        outputs = Path(args.outputs)
    else:
        from app.factory.paths import factory_outputs_root

        outputs = factory_outputs_root()

    blocking = inflight_legacy_builds(outputs)
    if not blocking:
        print(f"cutover preflight: no legacy build in flight under {outputs}")
        return 0
    print(f"cutover preflight: {len(blocking)} legacy build(s) still in flight under {outputs}:")
    for item in blocking:
        print(f"  - {item['output_dir']}  [{item['state']}]")
    print("Do not flip the default until these finish (or are confirmed stopped).")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
