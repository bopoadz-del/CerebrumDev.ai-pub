"""Whether a copied block is one the Store signed, of whatever day.

A block's card (``block.json``) names each of its files with its sha256
(``digests``) and carries the publisher's Ed25519 signature over them. The keys
stand in the Store's own registry (``data/publishers.json``). This is the check
the Store's verifier makes, for a copy that lies outside the Store.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Iterable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

CARD = "block.json"
PUBLISHERS = Path("data") / "publishers.json"


def _canonical(payload: Any) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _object(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _same(path: Path, sha256: Any) -> bool:
    """The file has the hash the card names, byte for byte or with its line ends as a
    Windows checkout leaves them: the Store signs over plain line ends."""
    try:
        data = path.read_bytes()
    except OSError:
        return False
    named = str(sha256).strip().lower()
    return named in (hashlib.sha256(data).hexdigest(), hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest())


def signed_by_the_store(copy: Path, store_root: Path, files: Iterable[str]) -> bool:
    """True when the card is this folder's own (its ``id``), its signature is a publisher's of this Store who is not revoked,
    the card is as it was signed, and ``files`` (the copy's, by relative path) are the
    ones the card names, each unchanged, and no more."""
    card = _object(Path(copy) / CARD)
    digests, publisher = card.get("digests"), card.get("publisher_id")
    if not isinstance(digests, dict) or not card.get("signature") or card.get("id") != Path(copy).name:
        return False
    known = [p for p in _object(Path(store_root) / PUBLISHERS).get("publishers") or [] if p.get("publisher_id") == publisher]
    if len(known) != 1 or known[0].get("revoked_at") or known[0].get("tier") == "revoked":
        return False
    body = {k: v for k, v in card.items() if k not in ("signature", "digests")}
    if hashlib.sha256(_canonical(body)).hexdigest() != str(digests.get(CARD, "")).lower():
        return False
    try:
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(known[0]["public_key"]))
        key.verify(base64.b64decode(card["signature"]), _canonical({"publisher_id": publisher, "digests": digests}))
    except (InvalidSignature, KeyError, ValueError, TypeError, binascii.Error):
        return False
    named = {name for name in digests if name != CARD}
    return set(files) == {*named, CARD} and all(_same(Path(copy) / name, digests[name]) for name in named)
