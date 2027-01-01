"""A built product running as its user would run it: on a port of its own, from a clean
copy, with nothing of the Factory's in reach.

``LiveProduct`` starts the start command the Writer declared, on a bare interpreter with
only the packages the product lists, the one way a customer's code is run
(``product_process``): it can write in its own copy and nowhere else, within limits, and
nothing it started stays behind. It can be stopped and started again with what it holds, or started clean. People send it requests, each with a
sign-in of their own, and look at its pages in a real browser (``live_page``). Its mail
and its calls to other services go to ``outside``.

Nothing here judges. What the product answered is given back as it was.
"""

from __future__ import annotations

import base64
import contextlib
import os
import re
import shutil
import signal
import socket
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Protocol, Sequence

import httpx

from app.factory.flow.build_selftest import clean_path, on_bare_python, packages_dir
from app.factory.flow.live_page import Browser, BrowserFailed
from app.factory.flow.outside import HOST, Outside
from app.factory.flow.product_process import DiskWatch, end_product, start_product
from app.factory.flow.qa_brief import STARTS_OWN_VARIABLES
from app.factory.flow.qa_ground import round_ground, start_env

START_WAIT_S = 60.0
ANSWER_WAIT_S = 30.0
STOP_WAIT_S = 5.0
OUTPUT_CHARS = 1500


class DidNotStart(RuntimeError):
    """The product gave no answer after its start; the message holds what it printed."""


class NotAsked(ValueError):
    """What was asked of the product cannot be asked; the message says why."""


class _Start(Protocol):
    argv: Sequence[str]
    port: int
    health: str


class _Credential(Protocol):
    reply_field: str
    header: str
    scheme: str


def _held_port() -> socket.socket:
    """A free port, held: until it is closed the system gives that port to nobody else."""
    one = socket.socket()
    one.bind((HOST, 0))
    return one


class LiveProduct:
    def __init__(
        self,
        product_root: Path,
        start: _Start,
        *,
        settings: Optional[Mapping[str, str]] = None,
        data_dir_setting: Optional[str] = None,
        app_entry: Optional[str] = None,
        sign_in_path: str = "",
        credential: Optional[_Credential] = None,
    ) -> None:
        self.start, self.data_dir_setting, self.app_entry = start, data_dir_setting, app_entry
        self.sign_in_path, self.credential = sign_in_path, credential
        self._round = round_ground(Path(product_root), settings)
        self.ground, self._sealed = self._round.__enter__()
        self._process: Any = None
        self._mark: Optional[int] = None
        self._watch: Optional[DiskWatch] = None
        self._browser: Optional[Browser] = None
        self.heard: Dict[str, Any] = {}
        self._people: Dict[str, httpx.Client] = {}
        self._asked: Dict[str, str] = {}
        self.outside: Optional[Outside] = None
        self._held: Optional[socket.socket] = None
        try:
            self._holder = self.ground.parent
            self._as_built = self._holder / "as_built"
            shutil.copytree(self.ground, self._as_built, symlinks=True)
            self._own = self._holder / "own"
            (self._own / "python").mkdir(parents=True)
            self._path = clean_path(self.ground, self._own / "python")
            self.outside = Outside(self._own)
            # Held until the product starts: two products are open at once when a fault is tried
            # again, and with one port for both the first would answer for the second.
            self._held = _held_port()
            self.port = int(self._held.getsockname()[1])
            self.address = f"http://{HOST}:{self.port}"
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> "LiveProduct":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def close(self) -> None:
        self.stop()
        self._let_go()
        if self._browser is not None:
            self._browser.close()
        for person in self._people.values():
            person.close()
        if self.outside is not None:
            self.outside.close()
        self._round.__exit__(None, None, None)

    def _let_go(self) -> None:
        if self._held is not None:
            self._held.close()

    # ---- start and stop

    def places(self) -> Dict[str, Any]:
        """What a setting or a request may be given that is known only here."""
        assert self.outside is not None
        return {**self.outside.places, "address": self.address}

    def clean_start(self, settings: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
        """Start the product as it was built, holding nothing and knowing nobody."""
        asked = {str(name): str(value) for name, value in (settings or {}).items()}
        taken = sorted(name for name in asked if name.upper() in STARTS_OWN_VARIABLES)
        if taken:
            raise NotAsked(f"{', '.join(taken)} cannot be set: the start itself needs it")
        self.stop()
        shutil.rmtree(self.ground)
        shutil.copytree(self._as_built, self.ground, symlinks=True)
        for left in (self._holder / "outside", self._own / "data", self._own / "tmp"):
            shutil.rmtree(left, ignore_errors=True)
        (self._own / "data").mkdir()
        for person in self._people.values():
            person.close()
        self._people.clear()
        if self._browser is not None:
            try:
                self._browser.forget()
            except BrowserFailed:  # a browser that died holds no start: the next page starts a new one
                self._drop_browser()
        assert self.outside is not None
        self.outside.empty()
        self._asked = asked
        return self._run()

    def _drop_browser(self) -> None:
        """Close the browser that failed; the next page starts a new one."""
        browser, self._browser = self._browser, None
        assert browser is not None  # only a browser that was there can have failed
        with contextlib.suppress(Exception):  # a dead browser may not close cleanly either
            browser.close()

    def restart(self) -> Dict[str, Any]:
        """Stop the product and start it again with all it holds."""
        self.stop()
        return self._run()

    def stop(self) -> None:
        """Ask the product to stop, as its user's computer would; then end it and all it started."""
        process, self._process = self._process, None
        if process is None:
            return
        if os.name != "nt":
            try:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(STOP_WAIT_S)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                pass
        end_product(process, self._mark)

    def _environment(self) -> Dict[str, str]:
        assert self.outside is not None
        env = {**start_env(self.ground, self._sealed), **self._asked, "PATH": self._path, "PORT": str(self.port)}
        env["SSL_CERT_FILE"] = env["REQUESTS_CA_BUNDLE"] = str(self.outside.certificate["certificate"])
        if self.data_dir_setting:
            env[self.data_dir_setting] = str(self._own / "data")
        return env

    def _commands(self) -> List[List[str]]:
        """The declared command on this run's own port. One that names no port may
        listen on a port of its own all the same: then the app the plan names is
        served by the server the product lists."""
        port = re.compile(rf"(?<!\d){self.start.port}(?!\d)")
        found = [on_bare_python([port.sub(str(self.port), word) for word in self.start.argv], self._path)]
        if self.app_entry:
            found.append(on_bare_python(["python", "-m", "uvicorn", self.app_entry, "--host", HOST, "--port", str(self.port)], self._path))
        return found

    def _run(self) -> Dict[str, Any]:
        (self._own / "tmp").mkdir(exist_ok=True)
        began, said = time.monotonic(), ""
        for argv in self._commands():
            if self._answers_after(argv):
                return {"started": True, "seconds": round(time.monotonic() - began, 1)}
            self.stop()
            said = said or self.output()
        raise DidNotStart(f"the product gave no answer on its health path {self.start.health} after its start. It printed: {said}")

    def _answers_after(self, argv: List[str]) -> bool:
        beside = [packages_dir(self.ground), self._holder / "outside", self._own]
        self._let_go()
        with open(self._own / "output.txt", "ab") as output:
            try:
                self._process, self._mark = start_product(
                    argv, root=self.ground, env=self._environment(), scratch=self._own / "tmp", beside=beside,
                    stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                )
            except OSError as exc:
                output.write(f"could not start {argv[0]!r}: {exc}\n".encode())
                return False
        self._watch = DiskWatch([self.ground, *beside])
        until = time.monotonic() + START_WAIT_S
        while time.monotonic() < until and self._process.poll() is None:
            try:
                if httpx.get(self.address + self.start.health, timeout=5.0, trust_env=False).status_code < 500:
                    return True
            except httpx.HTTPError:
                time.sleep(0.2)
            else:
                time.sleep(0.5)
        return False

    def output(self) -> str:
        """The end of what the product printed."""
        path = self._own / "output.txt"
        return path.read_bytes().decode("utf-8", "replace")[-OUTPUT_CHARS:] if path.is_file() else ""

    # ---- people

    def _person(self, name: str) -> httpx.Client:
        if name not in self._people:
            self._people[name] = httpx.Client(base_url=self.address, timeout=ANSWER_WAIT_S, trust_env=False)
        return self._people[name]

    def _path_of(self, path: Any) -> str:
        """A path of this product, also when it is given as a whole address."""
        text = str(path)
        if text.startswith(self.address):
            text = text[len(self.address):] or "/"
        if not text.startswith("/") or text.startswith("//"):
            raise NotAsked(f"{text!r} is no path of the product: only the product itself is opened")
        return text

    def send(
        self, person: str, method: str, path: Any, *, query: Any = None, body: Any = None, form: Any = None,
        files: Optional[Mapping[str, Mapping[str, Any]]] = None, headers: Optional[Mapping[str, str]] = None,
    ) -> Dict[str, Any]:
        """One request by *person*, with the cookies and the sign-in they have, and what
        came back. A redirect is an answer and is not followed."""
        client, target = self._person(person), self._path_of(path)
        if self._watch is not None and self._watch.over():
            self.stop()
            return {"status": None, "body": self._watch.said(), "seconds": 0.0}
        parts = {
            name: (one.get("filename", name), base64.b64decode(one["content"]) if one.get("base64") else str(one.get("content", "")).encode(), one.get("type"))
            for name, one in (files or {}).items()
        }
        began = time.monotonic()
        try:
            reply = client.request(
                method.upper(), target, params=query, json=body, data=form, files=parts or None,
                headers={str(k): str(v) for k, v in (headers or {}).items()},
            )
        except httpx.HTTPError as exc:
            return {"status": None, "body": f"no answer: {type(exc).__name__}", "seconds": round(time.monotonic() - began, 2)}
        kind = reply.headers.get("content-type", "")
        said: Any
        try:
            said = reply.json()
        except ValueError:
            words = kind.startswith("text/") or not kind
            said = reply.text if words else f"{len(reply.content)} bytes, beginning {reply.content[:24]!r}"
        for cookie in client.cookies.jar:
            cookie.secure = False  # a browser sends such a cookie to its own machine without encryption too
        self._remember(client, target, said)
        told = {"status": reply.status_code, "type": kind, "body": said, "seconds": round(time.monotonic() - began, 2)}
        if reply.headers.get("location"):
            told["location"] = reply.headers["location"]
        if reply.status_code >= 500:
            told["printed"] = self.output()
        return told

    def _remember(self, client: httpx.Client, path: str, said: Any) -> None:
        """A product whose sign-in is no cookie declares where its token is and how it is
        carried (the plan's ``credential``): the person carries it from then on."""
        if self.credential is None or path.split("?")[0] != self.sign_in_path or not isinstance(said, dict):
            return
        token = said.get(self.credential.reply_field)
        if token:
            client.headers[self.credential.header] = f"{self.credential.scheme} {token}".strip()

    def page(self, person: str, size: str, path: Any = None, *, steps: Sequence[Mapping[str, Any]] = (), picture: bool = False,
             reload: bool = False) -> Dict[str, Any]:
        """What *person* sees; they are signed in on the page as they are for ``send``. What the
        page was answered and gave to keep is no part of what they see: it stands in ``heard``."""
        if self._browser is None:
            self._browser = Browser()
        client = self._person(person)
        ask: Dict[str, Any] = {"person": person, "steps": list(steps), "picture": picture}
        ask["cookies"] = [{"name": c.name, "value": c.value or "", "url": self.address} for c in client.cookies.jar]
        if path is not None:
            ask["address"] = self.address + self._path_of(path)
        if reload:
            ask["reload"] = True
        try:
            seen = self._browser.page(size, **ask)
        except BrowserFailed:
            self._drop_browser()
            raise
        self.heard = {name: seen.pop(name, []) for name in ("replies", "saved")}
        for cookie in seen.pop("cookies"):
            client.cookies.set(cookie["name"], cookie["value"], domain=cookie["domain"], path=cookie["path"])
        return seen
