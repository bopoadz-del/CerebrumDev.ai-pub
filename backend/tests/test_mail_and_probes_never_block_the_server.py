"""One slow mail server or one slow Store must not stop everybody else.

The audit's proof is run again: while a mail is on its way, and while /ready asks the Store,
another caller is answered at once.
"""

from __future__ import annotations

import asyncio
import threading
import time

import httpx
import pytest

from app import main
from app.core import accounts_store, mailer
from app.core.rate_limit import reset_rate_limits

SLOW_S = 1.5


@pytest.fixture()
def accounts(monkeypatch, tmp_path):
    monkeypatch.setenv("STORAGE_PATH", str(tmp_path / "storage"))
    monkeypatch.delenv("ACCOUNTS_DB_PATH", raising=False)
    monkeypatch.delenv("ACCOUNTS_DATABASE_URL", raising=False)
    monkeypatch.delenv("CEREBRUM_API_URL", raising=False)
    reset_rate_limits()
    account = accounts_store.create_account("someone@example.com", "pilot-pass-123")
    return accounts_store.issue_login_token(account["account_id"])


async def _beside(slow_call, began: threading.Event) -> tuple[float, httpx.Response]:
    """How long another caller waits while ``slow_call`` is being answered."""
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        slow = asyncio.create_task(slow_call(client))
        while not began.is_set() and not slow.done():
            await asyncio.sleep(0.01)
        asked = time.monotonic()
        other = await client.get("/version")
        waited = time.monotonic() - asked
        assert other.status_code == 200 and not slow.done(), "the slow call held the other one up"
        return waited, await slow


@pytest.mark.parametrize("path,sends,body", [
    ("/v1/auth/register", "send_verification_email", {"email": "new@example.com", "password": "pilot-pass-123"}),
    ("/v1/auth/forgot-password", "send_password_reset_email", {"email": "someone@example.com"}),
    ("/v1/auth/resend-verification", "send_verification_email", None),
])
def test_a_slow_mail_server_holds_nobody_else_up(accounts, monkeypatch, path, sends, body):
    began = threading.Event()

    def slow(email, token):
        began.set()
        time.sleep(SLOW_S)
        return True

    monkeypatch.setattr(mailer, sends, slow)
    headers = {"Authorization": f"Bearer {accounts}"}
    waited, answer = asyncio.run(_beside(lambda client: client.post(path, json=body, headers=headers), began))
    assert answer.status_code in (200, 201), answer.text
    assert waited < SLOW_S / 2


@pytest.mark.parametrize("probe", ["_probe_blocks", "_probe_storage"])
def test_a_slow_probe_holds_nobody_else_up(accounts, monkeypatch, probe):
    began = threading.Event()

    def slow():
        began.set()
        time.sleep(SLOW_S)
        return {"ok": True}

    monkeypatch.setattr(main, probe, slow)
    waited, answer = asyncio.run(_beside(lambda client: client.get("/ready"), began))
    assert answer.json()["checks"]["storage"] is True
    assert waited < SLOW_S / 2


@pytest.mark.parametrize("callers", [2, 30])
def test_ready_asks_once_however_many_ask_it(accounts, monkeypatch, callers):
    asked = []

    def probe():
        asked.append(1)
        time.sleep(0.2)
        return {"ok": True}

    monkeypatch.setattr(main, "_probe_blocks", probe)

    async def all_at_once():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
            first = await asyncio.gather(*(client.get("/ready") for _ in range(callers)))
            return [*first, await client.get("/ready"), await client.head("/ready")]

    answers = asyncio.run(all_at_once())
    assert len(asked) == 1 and len({one.status_code for one in answers}) == 1


@pytest.mark.parametrize("later,seen", [(main.READY_STANDS_S - 1, True), (main.READY_STANDS_S + 1, False)])
def test_a_disk_that_fails_is_seen_when_the_kept_answer_is_over(accounts, client, monkeypatch, later, seen):
    now = [1000.0]
    monkeypatch.setattr(main.time, "monotonic", lambda: now[0])
    assert client.get("/ready").json()["checks"]["storage"] is True
    monkeypatch.setattr(main, "_probe_storage", lambda: {"ok": False})
    now[0] += later
    answer = client.get("/ready")
    assert answer.json()["checks"]["storage"] is seen
    assert seen or answer.status_code == 503


@pytest.mark.parametrize("account,sent", [(None, 0), ({"account_id": "a", "email": "a@example.com", "email_verified": True}, 0)])
def test_no_mail_goes_to_an_account_that_is_gone_or_verified(accounts, client, monkeypatch, account, sent):
    mails = []
    monkeypatch.setattr(mailer, "send_verification_email", lambda *a: mails.append(a) or True)
    monkeypatch.setattr(accounts_store, "get_account", lambda account_id: account)
    answer = client.post("/v1/auth/resend-verification", headers={"Authorization": f"Bearer {accounts}"})
    assert answer.status_code == (404 if account is None else 200) and len(mails) == sent


@pytest.mark.parametrize("email", ["no-at-sign.example.com", "nobody@", "two words@example.com"])
def test_what_is_no_address_makes_no_account_and_sends_no_mail(accounts, monkeypatch, email):
    sent = []
    monkeypatch.setattr(mailer, "send_verification_email", lambda *said: sent.append(said))

    async def sign_up():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post("/v1/auth/register", json={"email": email, "password": "pilot-pass-123"})

    answer = asyncio.run(sign_up())
    assert (answer.status_code, answer.json()["detail"]) == (400, "Invalid email address")
    assert sent == [] and accounts_store.authenticate(email, "pilot-pass-123") is None
