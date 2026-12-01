"""Corrects #316 / #71 (with #308/#312): what the WRITER reads -- the compiled
brief, its domain pack, the whole-job system prompt and the blueprint
few-shot -- carries no status vocabulary of the Factory's own. A field's
allowed values are the words its brief or source states; the Factory's
keyless fallback vocabulary (``ENVELOPE_STATUS_VALUES``, read here, never
spelled) is for the keyless fallback spec only.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import app.factory.coder as coder
from app.factory.blueprint import load_blueprint
from app.factory.build.block_obligations import ENVELOPE_STATUS_VALUES
from app.factory.build.brief_compiler import compile_brief, synthesize_domain_pack
from app.factory.product_architect import plan_blueprint

ROOT = Path(__file__).resolve().parents[3]
BLUEPRINTS = [
    ROOT / "blueprints/examples/runner_smoke.yaml",
    ROOT / "blueprints/lettings/residential_lettings.v1.yaml",
]


def factory_vocab_hits(text: str) -> list:
    """Where the fallback vocabulary appears as a list (joined) or a value
    (quoted). Bare English words in prose are not a vocabulary."""
    hits = []
    joined = "|".join(ENVELOPE_STATUS_VALUES)
    if joined in text:
        hits.append(joined)
    for value in ENVELOPE_STATUS_VALUES:
        if f'"{value}"' in text or f"'{value}'" in text:
            hits.append(value)
    return hits


@pytest.mark.parametrize("path", BLUEPRINTS, ids=lambda p: p.stem)
def test_compiled_brief_states_no_factory_vocabulary(path):
    bp = load_blueprint(path)
    plan = plan_blueprint(bp)
    text = compile_brief(bp, plan).text
    assert "domain_acceptance_conditions" in text or "[check:domain_acceptance]" in text
    assert factory_vocab_hits(text) == []


@pytest.mark.parametrize("path", BLUEPRINTS, ids=lambda p: p.stem)
def test_domain_pack_acceptance_states_no_factory_vocabulary(path):
    bp = load_blueprint(path)
    pack = synthesize_domain_pack(bp, plan_blueprint(bp))
    conditions = pack["domain_acceptance_conditions"]
    assert conditions, "a blueprint with capabilities states acceptance conditions"
    assert factory_vocab_hits(json.dumps(pack)) == []


@pytest.mark.parametrize("caps", [
    ["stock_ledger", "supplier_orders"],
    ["tenant_leases", "rent_collection", "repairs"],
])
def test_whole_job_prompt_and_few_shot_supply_no_vocabulary(caps):
    assert factory_vocab_hits(coder._WHOLE_JOB_SYSTEM) == []
    shot_text = coder.blueprint_few_shot(caps, "P", "v")
    assert factory_vocab_hits(shot_text) == []
    shot = json.loads(shot_text[shot_text.index("{"):])
    fields = shot["specs"][caps[0]]["fields"]
    assert fields, "the worked example still shows a field"
    assert [f for f in fields if "allowed_values" in f] == []


@pytest.mark.parametrize("planted", [
    "- status fields use the vocabulary " + "|".join(ENVELOPE_STATUS_VALUES) + ".",
    json.dumps({"allowed_values": list(ENVELOPE_STATUS_VALUES)}),
])
def test_detector_fires_on_a_planted_vocabulary(planted):
    assert factory_vocab_hits(coder._WHOLE_JOB_SYSTEM + "\n" + planted) != []


@pytest.mark.parametrize("prose", [
    "fail-closed: phase N acceptance before phase N+1",
    "the ladder for that level open the next one; in progress work",
])
def test_detector_does_not_fire_on_prose(prose):
    assert factory_vocab_hits(prose) == []
