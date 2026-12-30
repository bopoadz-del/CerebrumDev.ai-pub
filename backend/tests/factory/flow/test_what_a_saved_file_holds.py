"""The words of the PDF, the workbook and the letter that a page gives to keep (``saved_files``):
real files, read from their bytes, and saved from a page by a real browser.

Two unlike products: a desk for purchase orders and a ward's doses."""

from __future__ import annotations

import base64
import http.server
import io
import threading
import zipfile
import zlib
from contextlib import contextmanager

import docx
import openpyxl
import pytest

from app.factory.flow import live_page, saved_files
from app.factory.flow.page_findings import IDS, Watch

from .test_stories_of_the_second_time import DESKS, WORDS
from .test_what_the_pages_show import ROWS, _of, _records, _reply, _seen


def _pdf(*lines):
    """A PDF of one page with these lines, its page packed as most programs pack it."""
    text = " T* ".join("(%s) Tj" % line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for line in lines)
    page = zlib.compress(f"BT /F1 12 Tf 14 TL 40 800 Td {text} ET".encode("latin-1"))
    parts = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
             b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
             b"<</Length %d/Filter/FlateDecode>>stream\n%s\nendstream" % (len(page), page), b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    made, places = b"%PDF-1.4\n", []
    for number, part in enumerate(parts, 1):
        places.append(len(made))
        made += b"%d 0 obj%s\nendobj\n" % (number, part)
    table = b"".join(b"%010d 00000 n \n" % place for place in places)
    return made + b"xref\n0 6\n0000000000 65535 f \n%strailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (table, len(made))


def _workbook(*lines):
    book, kept = openpyxl.Workbook(), io.BytesIO()
    book.active.append(["", "first"])
    second = book.create_sheet("Second")
    for line in lines:
        second.append(["row", None, line])
    book.save(kept)
    return kept.getvalue()


def _letter(*lines):
    letter, kept = docx.Document(), io.BytesIO()
    letter.add_paragraph(lines[0])
    letter.sections[0].header.paragraphs[0].text = "at the top"
    table = letter.add_table(rows=0, cols=2)
    for line in lines[1:]:
        table.add_row().cells[1].text = line
    letter.save(kept)
    return kept.getvalue()


MAKES = {"all.pdf": _pdf, "all.xlsx": _workbook, "all.docx": _letter}


def _zip(**files):
    kept = io.BytesIO()
    with zipfile.ZipFile(kept, "w", zipfile.ZIP_DEFLATED) as packed:
        for name, text in files.items():
            packed.writestr(name.replace("__", "/").replace("_dot_", "."), text)
    return kept.getvalue()


@pytest.mark.parametrize("name", list(DESKS))
@pytest.mark.parametrize("file", list(MAKES))
def test_every_line_of_the_file_is_read(name, file):
    said, rid = ROWS[name][0]
    read = saved_files.words(MAKES[file](f"Kept (all): {said}", str(rid)))
    assert f"Kept (all): {said}" in read and str(rid) in read.split()
    assert ("Second" in read) is (file == "all.xlsx") and ("at the top" in read) is (file == "all.docx")


@pytest.mark.parametrize("data", [
    b"%PDF-1.4 cut off", _pdf(""), b"PK\x03\x04 cut off", _zip(notes_dot_txt="hello"), b"\x89PNG\r\n\x00\x00", b"",
], ids=["a broken pdf", "a pdf with no words", "a broken zip", "a zip of texts", "a picture", "nothing"])
def test_a_file_that_holds_no_words_is_not_read_and_stops_nothing(data):
    assert saved_files.words(data) is None


@pytest.mark.parametrize("limit, read", [(100, False), (10_000_000, True)])
def test_a_file_that_is_far_larger_once_unpacked_is_not_read(monkeypatch, limit, read):
    monkeypatch.setattr(saved_files, "UNPACKED_BYTES", limit)
    assert (saved_files.words(_workbook("a line")) is not None) is read


@pytest.mark.parametrize("cell", ["XFD1048576", "D9000"])
def test_one_cell_far_away_does_not_make_the_sheet_too_large_to_read(monkeypatch, cell):
    """The rows above it are as wide as it is: they are looked at up to a limit, and what was read by then is kept."""
    monkeypatch.setattr(saved_files, "LOOKED_AT_CELLS", 100_000)
    book, kept = openpyxl.Workbook(), io.BytesIO()
    book.active["A1"], book.active[cell] = "PO-71", "far"
    book.save(kept)
    said = saved_files.words(kept.getvalue())
    assert "PO-71" in said and ("far" in said) is (cell == "D9000") and len(said) < 20_000


@pytest.mark.parametrize("kept", [5, 12])
def test_no_more_than_the_limit_is_kept(monkeypatch, kept):
    monkeypatch.setattr(saved_files, "KEPT_CHARS", kept)
    assert len(saved_files.words(_pdf("a long line of words"))) == kept


@pytest.mark.parametrize("saved, told", [
    ({"name": "a.csv", "text": "x,1\n"}, {"name": "a.csv", "text": "x,1\n"}),
    ({"name": "big.pdf", "text": None}, {"name": "big.pdf", "text": None}),
    ({"name": "a.pdf", "text": None, "bytes": base64.b64encode(_pdf("order 7")).decode()}, {"name": "a.pdf", "text": "order 7"}),
])
def test_a_saved_file_is_told_with_its_words_and_without_its_bytes(saved, told):
    assert saved_files.read(saved) == told


@contextmanager
def _giving(files):
    page = "".join(f"<a href='/{name}' download='{name}'>Keep {name}</a> " for name in files)

    class Answer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = files.get(self.path.strip("/"), f"<!doctype html><title>Files</title>{page}".encode())
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream" if self.path.strip("/") in files else "text/html")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            """Quiet."""

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("name", list(DESKS))
def test_an_internal_id_in_a_file_the_browser_saved_is_told(name):
    thing, (said, rid) = WORDS[name][0], ROWS[name][0]
    texts = {"all.txt": f"{said}\n{rid}\n", "all.md": f"# Kept\n\n| {said} | {rid} |\n"}
    read = {**{file: make(said, str(rid)) for file, make in MAKES.items()}, **{file: text.encode() for file, text in texts.items()}}
    files = {**read, "scan.pdf": _pdf("")}
    with _giving(files) as address, live_page.Browser() as browser:
        seen = browser.page("computer", person="Ana", address=address, steps=[{"press": f"Keep {file}"} for file in files])
    assert seen["stopped"] == "" and sorted(one["name"] for one in seen["saved"]) == sorted(files) and not any("bytes" in one for one in seen["saved"])
    watch = Watch(DESKS[name].plan())
    _seen(watch, replies=[_reply("POST", f"/{thing}s", _records(name, 0)[0])], saved=seen["saved"], where="Step 3")
    found = _of(watch, IDS)
    assert found and sum(one["times"] for one in found) == len(read)
    assert "Step 3: the file 'scan.pdf' holds no words that could be read" in watch.report()["not_tried"]


@pytest.mark.parametrize("lines, kept", [(["one", "two", "three", "four"], "one\ntwo\nth"), (["a long first line", "next"], "a long fir")])
def test_no_line_is_asked_for_once_enough_is_kept(monkeypatch, lines, kept):
    """words: what is past the limit is neither kept nor read."""
    asked = []

    def given(_data):
        for line in lines:
            asked.append(line)
            yield line

    monkeypatch.setattr(saved_files, "KEPT_CHARS", 10)
    monkeypatch.setattr(saved_files, "_lines", given)
    assert saved_files.words(b"any") == kept and asked != lines
