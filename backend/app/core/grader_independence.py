"""The independent grader's setting, ``CEREBRUM_GRADER_LLM_*``, and the rule
that the grader is never the model it grades (The_Level #6).

Moved here unchanged from ``app.factory.build.grader`` so the old build and
the new flow read ONE setting with ONE reader; ``app.factory.build.grader``
imports every name back. Nothing here names a provider or a model.
"""

from __future__ import annotations

from typing import Dict, Mapping, Optional
import os
from urllib.parse import urlparse

#: The dedicated grader-model config (deliberately separate from the
#: writer's coder config -- independence is chosen by configuration, never
#: assumed). All three must be present for Layer 2 to run.
GRADER_LLM_KEY_ENV = "CEREBRUM_GRADER_LLM_API_KEY"
GRADER_LLM_BASE_URL_ENV = "CEREBRUM_GRADER_LLM_BASE_URL"
GRADER_LLM_MODEL_ENV = "CEREBRUM_GRADER_LLM_MODEL"
GRADER_LLM_VERSION_ENV = "CEREBRUM_GRADER_LLM_VERSION"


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
