"""The words in a file that a page gave to keep: a PDF, a workbook or a letter, as a person reads them.

What kind of file it is, its own first bytes say, never its name. A picture holds no words, so
a PDF that is a scan gives none: ``None`` is "not read", and the caller says so.
"""

from __future__ import annotations

import base64
import io
import logging
import zipfile
from typing import Any, Dict, Iterable, Iterator, Mapping, Optional

logger = logging.getLogger("cerebrumdev.factory.flow")

#: How much of one file's words is kept, as of a text file (``page_driver.cjs``), and how large it may be once unpacked.
KEPT_CHARS = 200_000
UNPACKED_BYTES = 50_000_000
#: How many cells of a workbook are looked at: one cell far down makes every row above it as wide as itself.
LOOKED_AT_CELLS = 2_000_000


def _pdf(data: bytes) -> Iterator[str]:
    from pypdf import PdfReader

    for page in PdfReader(io.BytesIO(data)).pages:
        yield page.extract_text() or ""


def _workbook(data: bytes) -> Iterator[str]:
    import openpyxl

    book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    left = LOOKED_AT_CELLS
    try:
        for sheet in book.worksheets:
            yield sheet.title
            for row in sheet.iter_rows(values_only=True):
                left -= len(row)
                if left < 0:
                    return
                yield "\t".join("" if cell is None else str(cell) for cell in row).rstrip("\t")
    finally:
        book.close()


def _letter(data: bytes) -> Iterator[str]:
    import docx

    letter = docx.Document(io.BytesIO(data))
    parts = [letter, *(part for section in letter.sections for part in (section.header, section.footer))]
    for part in parts:
        yield from (line.text for line in part.paragraphs)
        for table in part.tables:
            yield from ("\t".join(cell.text for cell in row.cells) for row in table.rows)


def _lines(data: bytes) -> Iterable[str]:
    if data.startswith(b"%PDF"):
        return _pdf(data)
    with zipfile.ZipFile(io.BytesIO(data)) as packed:
        if sum(one.file_size for one in packed.infolist()) > UNPACKED_BYTES:
            raise ValueError("it is too large once unpacked")
        names = packed.namelist()
    if "xl/workbook.xml" in names:
        return _workbook(data)
    if "word/document.xml" in names:
        return _letter(data)
    raise ValueError("it is no workbook and no letter")


def words(data: bytes) -> Optional[str]:
    """The words of the file, or None where it holds none that can be read."""
    try:
        kept, room = [], KEPT_CHARS
        for line in _lines(data):
            kept.append(line[:room])
            room -= len(line) + 1
            if room <= 0:
                break
        said = "\n".join(kept)
    except Exception as exc:  # noqa: BLE001 — what the product gave may be broken in any way
        logger.info("flow page walk: a saved file was not read: %s", type(exc).__name__)
        return None
    return said if said.strip() else None


def read(saved: Mapping[str, Any]) -> Dict[str, Any]:
    """A saved file as the browser told it, with its words in place of its bytes."""
    told = {key: value for key, value in saved.items() if key != "bytes"}
    if saved.get("text") is None and saved.get("bytes"):
        told["text"] = words(base64.b64decode(saved["bytes"]))
    return told
