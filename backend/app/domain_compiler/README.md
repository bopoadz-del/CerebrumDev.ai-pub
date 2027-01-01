# Domain Intelligence Compiler

Turns a donor repository into a **candidate** Domain Pack that records where
each item came from, then validates it against the Reasoning Kernel's schemas.

It is a command-line tool. Nothing in the Factory's builds or its API calls it.
Its tests are in `backend/tests/compiler/test_domain_compiler.py`.

## Pipeline

```
scout  ->  compile  ->  validate  ->  publish / install
```

- `scout`: reads the donor's Python by its syntax tree and lists candidate
  formulas, rules, workflows and approvals with file and line, and whether a
  test was found for each. It never reads docstrings as code. Files that cannot
  be parsed are skipped.
- `compile`: generates and writes a candidate pack. **Every artifact is
  `candidate`.** Expressions, inputs and outputs are not extracted; a person
  has to fill them in. It also reports duplicates and contradictions, and
  writes templates for missing tests, workflow diagrams (stateDiagram-v2), role
  matrices and oracles. An invalid pack is not written.
- `validate`: checks the pack against the kernel's `DomainPack` schema. The
  schema is read from the checkout named in `CEREBRUM_BLOCKS_PATH`, then from
  a neighbouring `Cerebrum-Blocks` checkout, and otherwise from the pinned copy
  in `kernel_schemas_pinned.py`. The pinned copy is a snapshot and can be older
  than the Store. Anything not marked `candidate`, or with its source missing,
  is refused.
- `publish` / `install`: copies the pack to a domain-pack root, or into a
  generated product.

## Usage (from `backend/`, in the backend virtual environment)

```bash
python -m app.domain_compiler.cli scout    --repo /path/to/donor --commit HASH --paths app/core --out scout.json
python -m app.domain_compiler.cli compile  --report scout.json --domain-id my_ops --name "My Ops" --out ./packed
python -m app.domain_compiler.cli validate --pack ./packed/my_ops/pack.json
python -m app.domain_compiler.cli publish  --pack ./packed/my_ops/pack.json --dest /path/to/Cerebrum-Blocks
python -m app.domain_compiler.cli install  --pack ./packed/my_ops/pack.json --product /path/to/product
```

## Certification policy

The compiler emits `candidate` only. Promotion to `technically_verified`,
`domain_review_required` or `domain_approved` happens only through the Store's
gate process.
