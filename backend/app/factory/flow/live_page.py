"""A page of a running product, seen in a real browser at the size of a phone and of a
computer.

``page_driver.cjs`` drives the browser that is in the server image; this module starts it
and reads what it saw. The browser gets a plain environment: no setting of the server
reaches it, and so no key does.

``prove_browser`` opens one page of its own at both sizes and says what was seen. It is
asked on the live server, where it was never tried (``GET /v1/admin/live-page``): that a
browser is in the image does not say that it opens a page there.
"""

from __future__ import annotations

import http.server
import json
import logging
import os
import queue
import shutil
import subprocess
import threading
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Sequence

from app.factory.flow import saved_files

logger = logging.getLogger(__name__)

DRIVER = Path(__file__).with_name("page_driver.cjs")
#: What is meant by a phone and by a computer: the part of the page seen at once.
SIZES: Dict[str, Dict[str, int]] = {"phone": {"width": 390, "height": 844}, "computer": {"width": 1280, "height": 900}}
#: What a browser needs of the server's environment to start at all; none is a secret.
PASSED_ON = ("PATH", "HOME", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "USERPROFILE", "LOCALAPPDATA", "NODE_PATH",
             "PLAYWRIGHT_BROWSERS_PATH")
TIMEOUT_S = 90.0

_WORDS = "The browser opened this page."
_PAGE = (
    '<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"><title>page</title></head>'
    f"<body><p>{_WORDS}</p><p id='w'></p><script>document.getElementById('w').textContent = 'width ' + window.innerWidth</script></body></html>"
).encode("utf-8")


class BrowserFailed(RuntimeError):
    """The browser did not open the page; the message is its own reason."""


def _browser_env(node: str) -> Dict[str, str]:
    env = {name: os.environ[name] for name in PASSED_ON if name in os.environ}
    beside = str(Path(node).resolve().parent.parent / "lib" / "node_modules")  # where npm puts what is installed for all
    env["NODE_PATH"] = os.pathsep.join(filter(None, (beside, env.get("NODE_PATH", ""))))
    return env


class Browser:
    """One browser of the running server. Each person who uses it has pages and a
    sign-in of their own, which stay as they were left until ``forget``."""

    def __init__(self, timeout_s: float = TIMEOUT_S) -> None:
        node = shutil.which("node")
        if node is None:
            raise BrowserFailed("node is not on this server, and the browser is started by it")
        self.timeout_s = timeout_s
        self._process = subprocess.Popen(
            [node, str(DRIVER)], env=_browser_env(node), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8",
        )
        self._lines: "queue.Queue[str]" = queue.Queue()
        self._said: List[str] = []
        self._readers = [
            threading.Thread(target=self._read, args=(self._process.stdout, self._lines.put, ""), daemon=True),
            threading.Thread(target=self._read, args=(self._process.stderr, self._said.append, None), daemon=True),
        ]
        for reader in self._readers:
            reader.start()
        self._answer()

    @staticmethod
    def _read(stream: Any, keep: Any, at_end: Any) -> None:
        for line in stream:
            keep(line)
        if at_end is not None:
            keep(at_end)

    def _answer(self) -> Dict[str, Any]:
        try:
            line = self._lines.get(timeout=self.timeout_s)
        except queue.Empty:
            self.close()
            raise BrowserFailed(f"the browser gave no answer in {self.timeout_s:g} seconds") from None
        if not line:
            self._readers[1].join(5)
            raise BrowserFailed(" ".join(" ".join(self._said).split())[:600] or "the browser ended")
        return json.loads(line)

    def _ask(self, ask: Mapping[str, Any]) -> Dict[str, Any]:
        assert self._process.stdin is not None
        try:
            self._process.stdin.write(json.dumps(ask) + "\n")
            self._process.stdin.flush()
        except (OSError, ValueError) as exc:
            raise BrowserFailed("the browser has ended") from exc
        said = self._answer()
        if not said["ok"]:
            raise BrowserFailed(said["why"])
        return said

    def page(self, size: str, **ask: Any) -> Dict[str, Any]:
        """What a person sees at *size* once *steps* are done on the page at *address*,
        or on the page they were on. The other names are the driver's (``page_driver.cjs``)."""
        seen = self._ask({"do": "page", "size": SIZES[size], **ask})["seen"]
        return {**seen, **({"saved": [saved_files.read(one) for one in seen["saved"]]} if seen.get("saved") else {})}

    def forget(self) -> None:
        self._ask({"do": "forget"})

    def close(self) -> None:
        self._process.kill()
        self._process.wait()
        for stream in (self._process.stdin, self._process.stdout, self._process.stderr):
            if stream is not None:
                with suppress(OSError):
                    stream.close()

    def __enter__(self) -> "Browser":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


def see_page(address: str, sizes: Sequence[str] = tuple(SIZES), timeout_s: float = TIMEOUT_S) -> List[Dict[str, Any]]:
    """Open *address* at each of *sizes*; one row of facts for each, in that order."""
    with Browser(timeout_s) as browser:
        return [{"name": size, **browser.page(size, person=size, address=address)} for size in sizes]


class _OnePage(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - the name http.server calls
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(_PAGE)))
        self.end_headers()
        self.wfile.write(_PAGE)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the name http.server gives it
        """To the server's own log, and only when it is asked for detail."""
        logger.debug("own page: " + format, *args)


@contextmanager
def _own_page() -> Iterator[str]:
    """One small page on a free port of this machine, for as long as it is looked at."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _OnePage)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()


def prove_browser() -> Dict[str, Any]:
    """Whether a page opens here at both sizes: ``ok``, what was seen, and why not."""
    try:
        with _own_page() as address:
            seen = see_page(address)
    except BrowserFailed as exc:
        return {"ok": False, "seen": [], "why": str(exc)}
    wrong = [
        f"{row['name']}: status {row['status']}, {row['width']} wide, {row['picture_bytes']} bytes of picture"
        for row in seen
        if not (
            row["status"] == 200 and row["width"] == SIZES[row["name"]]["width"]
            and _WORDS in row["text"] and f"width {row['width']}" in row["text"] and row["picture_bytes"] > 0
        )
    ]
    ok = not wrong and [row["name"] for row in seen] == list(SIZES)
    return {"ok": ok, "seen": seen, "why": "; ".join(wrong)}
