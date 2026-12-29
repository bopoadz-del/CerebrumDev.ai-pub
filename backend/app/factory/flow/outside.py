"""What stands outside a product while it is tried: a mail server that keeps every
message, and a web address that keeps everything sent to it.

A product is pointed at them by its own settings. Each can be made to work, to refuse or
to stay silent, so what the product does when the service outside it is gone is seen
too. The mail server takes a plain connection, one that turns to encryption on the way
(STARTTLS) and one that is encrypted from the start, with a certificate made for the
run; a product that checks certificates trusts it through ``certificate``.
"""

from __future__ import annotations

import base64
import datetime
import email
import email.policy
import html.parser
import http.server
import ipaddress
import json
import re
import socketserver
import ssl
import threading
from pathlib import Path
from typing import Any, Dict, List

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

HOST = "127.0.0.1"
#: How a service outside behaves: it does its work, it says no, or it never answers.
WORKS, REFUSES, SILENT = "works", "refuses", "silent"
BEHAVIOURS = (WORKS, REFUSES, SILENT)
#: The names of what a run knows of its mail server and its web address (``Outside.places``).
PLACES = ("mail.host", "mail.port", "mail.encrypted_port", "web.address", "certificate")
_LINK = re.compile(r"https?://[^\s\"'<>)\]]+")
_LINE_LIMIT = 65536


def make_certificate(folder: Path) -> Dict[str, Path]:
    """A certificate for this machine and its key, for one run."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    names = x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address(HOST))])
    usage = x509.KeyUsage(
        digital_signature=True, key_cert_sign=True, crl_sign=True, content_commitment=False, key_encipherment=False,
        data_encipherment=False, key_agreement=False, encipher_only=False, decipher_only=False,
    )
    made = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=2))
        .add_extension(names, critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(usage, critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    files = {"certificate": Path(folder) / "outside_cert.pem", "key": Path(folder) / "outside_key.pem"}
    files["certificate"].write_bytes(made.public_bytes(serialization.Encoding.PEM))
    files["key"].write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return files


class _Words(html.parser.HTMLParser):
    """The words of a page or a message that a person sees."""

    UNSEEN = frozenset({"script", "style"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.words: List[str] = []
        self.inside: List[str] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        self.words.append(" ")
        self.inside += [tag] if tag in self.UNSEEN else []

    def handle_endtag(self, tag: str) -> None:
        self.words.append(" ")
        if tag in self.inside:
            self.inside.remove(tag)

    def handle_data(self, data: str) -> None:
        self.words += [] if self.inside else [data]


def _plain(page: str) -> str:
    reader = _Words()
    reader.feed(page)
    reader.close()
    return "\n".join(line for line in (raw.strip() for raw in "".join(reader.words).splitlines()) if line)


def read_message(raw: bytes, sender: str, receivers: List[str]) -> Dict[str, Any]:
    """One message as its reader sees it: to whom, from whom, the words and every link."""
    message = email.message_from_bytes(raw, policy=email.policy.default)
    texts, links, files = [], [], []
    for part in message.walk():
        if part.is_multipart():
            continue
        if part.get_filename():
            files.append(part.get_filename())
        elif part.get_content_maintype() == "text":
            words, page = part.get_content(), part.get_content_subtype() == "html"
            links += _LINK.findall(html.unescape(words) if page else words)
            texts.append(_plain(words) if page else words.strip())
    return {
        "to": receivers, "from": sender, "subject": str(message.get("subject", "")),
        "text": "\n\n".join(texts), "links": list(dict.fromkeys(links)), "files": files,
    }


class _Quiet(socketserver.ThreadingTCPServer):
    allow_reuse_address = False
    daemon_threads = True
    outside: "Outside"
    encrypted = False


class _Mail(socketserver.StreamRequestHandler):
    """The few words of SMTP a product's mail library speaks."""

    server: _Quiet

    def setup(self) -> None:
        if self.server.encrypted:
            self.request = self.server.outside.tls.wrap_socket(self.request, server_side=True)
        super().setup()

    def handle(self) -> None:
        outside = self.server.outside
        if outside.mail == SILENT:
            outside.wait_while_silent("mail")
            return
        if outside.mail == REFUSES:
            self._say("421 the mail service is not available")
            return
        self._say("220 mail ready")
        self.sender, self.receivers = "", []
        while line := self.rfile.readline(_LINE_LIMIT):
            said = line.decode("utf-8", "replace").strip()
            command = (said.split() or [""])[0].upper()
            answer = self.ANSWERS.get(command)
            if answer is None:
                self._say("250 ok")
            else:
                answer(self, said)
            if command == "QUIT":
                return

    def _greet(self, said: str) -> None:
        offers = ["localhost", "AUTH PLAIN LOGIN", "8BITMIME", "SMTPUTF8"]
        offers += [] if isinstance(self.request, ssl.SSLSocket) else ["STARTTLS"]
        for offer in offers[:-1]:
            self._say(f"250-{offer}")
        self._say(f"250 {offers[-1]}")

    def _encrypt(self, said: str) -> None:
        self._say("220 go on")
        self.request = self.server.outside.tls.wrap_socket(self.request, server_side=True)
        super().setup()

    def _from(self, said: str) -> None:
        self.sender, self.receivers = self._address(said), []
        self._say("250 ok")

    def _to(self, said: str) -> None:
        self.receivers.append(self._address(said))
        self._say("250 ok")

    def _take(self, said: str) -> None:
        self._say("354 go on")
        self.server.outside.keep_message(read_message(self._body(), self.sender, self.receivers))
        self._say("250 kept")

    def _leave(self, said: str) -> None:
        self._say("221 bye")

    def _say(self, line: str) -> None:
        self.wfile.write(line.encode("utf-8") + b"\r\n")
        self.wfile.flush()

    def _sign_in(self, said: str) -> None:
        """Any name and password will do: this is no test of the mail account."""
        parts = said.split()
        if len(parts) > 1 and parts[1].upper() == "LOGIN":
            for asked in ("Username:", "Password:")[len(parts) - 2:]:
                self._say("334 " + base64.b64encode(asked.encode()).decode())
                self.rfile.readline(_LINE_LIMIT)
        elif len(parts) == 2:
            self._say("334 ")
            self.rfile.readline(_LINE_LIMIT)
        self._say("235 signed in")

    @staticmethod
    def _address(said: str) -> str:
        found = re.search(r"<([^>]*)>", said)
        return found.group(1) if found else said.partition(":")[2].strip()

    def _body(self) -> bytes:
        lines = []
        while True:
            line = self.rfile.readline(_LINE_LIMIT)
            if not line or line in (b".\r\n", b".\n"):
                return b"".join(lines)
            lines.append(line[1:] if line.startswith(b"..") else line)

    #: The commands of the protocol (RFC 5321, 3207, 4954) that need more than "ok".
    ANSWERS = {
        "EHLO": _greet, "STARTTLS": _encrypt, "AUTH": _sign_in, "MAIL": _from, "RCPT": _to, "DATA": _take, "QUIT": _leave,
    }


class _Web(http.server.BaseHTTPRequestHandler):
    """Takes whatever a product sends to a service on the web, and says it is well."""

    server: _Quiet

    def _take(self) -> None:
        outside = self.server.outside
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8", "replace")
        if outside.web == SILENT:
            outside.wait_while_silent("web")
            return
        works = outside.web == WORKS
        if works:
            outside.keep_sent({"method": self.command, "path": self.path, "body": body})
        said = json.dumps({"ok": works}).encode()
        self.send_response(200 if works else 503)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(said)))
        self.end_headers()
        self.wfile.write(said)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _take

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the name http.server gives it
        self.server.outside.said.append(format % args)


class Outside:
    """The mail server and the web address of one run. ``places`` are what a product's
    settings may be given to reach them."""

    def __init__(self, folder: Path) -> None:
        self.certificate = make_certificate(folder)
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.load_cert_chain(self.certificate["certificate"], self.certificate["key"])
        self.mail = self.web = WORKS
        self.said: List[str] = []
        self._messages: List[Dict[str, Any]] = []
        self._sent: List[Dict[str, Any]] = []
        self._changed = threading.Condition()
        self._closed = False
        self._servers = [self._serve(_Mail), self._serve(_Mail, encrypted=True), self._serve(_Web)]
        ports = [server.server_address[1] for server in self._servers]
        self.places: Dict[str, Any] = {
            "mail.host": "localhost", "mail.port": ports[0], "mail.encrypted_port": ports[1],
            "web.address": f"http://localhost:{ports[2]}", "certificate": str(self.certificate["certificate"]),
        }

    def _serve(self, handler: Any, *, encrypted: bool = False) -> _Quiet:
        server = _Quiet((HOST, 0), handler)
        server.outside, server.encrypted = self, encrypted
        server.handle_error = lambda request, address: self.said.append(f"a connection from {address} broke off")  # type: ignore[method-assign]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    def keep_message(self, message: Dict[str, Any]) -> None:
        with self._changed:
            self._messages.append(message)
            self._changed.notify_all()

    def keep_sent(self, sent: Dict[str, Any]) -> None:
        with self._changed:
            self._sent.append(sent)
            self._changed.notify_all()

    def behave(self, *, mail: str = "", web: str = "") -> None:
        with self._changed:
            self.mail, self.web = mail or self.mail, web or self.web
            self._changed.notify_all()

    def wait_while_silent(self, service: str) -> None:
        with self._changed:
            self._changed.wait_for(lambda: self._closed or getattr(self, service) != SILENT)

    def messages(self, *, at_least: int = 0, wait_s: float = 0.0) -> List[Dict[str, Any]]:
        """Every message so far, once there are *at_least* so many or the wait is over."""
        with self._changed:
            self._changed.wait_for(lambda: len(self._messages) >= at_least, timeout=wait_s)
            return list(self._messages)

    def sent(self) -> List[Dict[str, Any]]:
        with self._changed:
            return list(self._sent)

    def empty(self) -> None:
        with self._changed:
            self._messages.clear()
            self._sent.clear()
            self.mail = self.web = WORKS
            self._changed.notify_all()

    def close(self) -> None:
        with self._changed:
            self._closed = True
            self._changed.notify_all()
        for server in self._servers:
            server.shutdown()
            server.server_close()
