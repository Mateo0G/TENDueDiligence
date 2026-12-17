"""Legacy Office and RTF extraction (app/legacy_formats.py), on streams
built in the test."""
import struct

from app import ingest, legacy_formats


def _word_streams(pieces: list[tuple[str, bool]]) -> tuple[bytes, bytes]:
    """A WordDocument stream holding `pieces` (text, compressed?) and a
    table stream with their piece table, the way Word 97+ lays them out."""
    word = bytearray(0x800)
    cps, pcds, cp = [0], [], 0
    for text, compressed in pieces:
        fc = len(word)
        if compressed:
            word += text.encode("cp1252")
            pcds.append(0x40000000 | (fc * 2))
        else:
            word += text.encode("utf-16-le")
            pcds.append(fc)
        cp += len(text)
        cps.append(cp)
    plc = struct.pack(f"<{len(cps)}I", *cps) + b"".join(struct.pack("<HIH", 0, fc, 0) for fc in pcds)
    clx = b"\x01" + struct.pack("<H", 2) + b"\x00\x00" + b"\x02" + struct.pack("<I", len(plc)) + plc
    table = b"\x00" * 16 + clx
    struct.pack_into("<II", word, legacy_formats._FC_CLX, 16, len(clx))
    return bytes(word), table


def test_doc_piece_table_mixed_encodings_and_fields():
    word, table = _word_streams([
        ("BYLAWS\rSection 1. Meetings \u201cannual\u201d.\r", True),
        ("Price \x13 HYPERLINK \"x\" \x14see p. 4\x15 \u2014 \u20ac5\r", False),
        ("Cell A\x07Cell B\x07\x07", True),
    ])
    text = legacy_formats.doc_text_from_streams(word, table)
    assert "BYLAWS\nSection 1. Meetings \u201cannual\u201d." in text
    assert "Price see p. 4 \u2014 \u20ac5" in text and "HYPERLINK" not in text
    assert "Cell A | Cell B" in text


def _rec(rtype: int, body: bytes, container: bool = False) -> bytes:
    return struct.pack("<HHI", 0xF if container else 0, rtype, len(body)) + body


def test_ppt_text_atoms_split_into_slides():
    slides = (_rec(0x03F3, b"\x00" * 20) + _rec(0x0FA8, b"Company overview") + _rec(0x0FA0, "Revenue \u20ac2M".encode("utf-16-le"))
              + _rec(0x03F3, b"\x00" * 20) + _rec(0x0FA8, b"Team"))
    stream = _rec(0x03E8, _rec(0x0FF0, slides, container=True), container=True)
    assert legacy_formats.ppt_slides_from_stream(stream) == ["Company overview\nRevenue \u20ac2M", "Team"]


def test_rtf_text():
    rtf = (rb"{\rtf1\ansi{\fonttbl{\f0 Times;}}{\*\generator Word;}\f0 Bylaws of Acme\par "
           rb"Caf\'e9 \u8220?quoted\u8221? text\par {\field{\*\fldinst HYPERLINK x}{\fldrslt link}}\cell B\row}")
    text = legacy_formats.rtf_text(rtf)
    assert text.startswith("Bylaws of Acme\nCaf\u00e9 \u201cquoted\u201d text")
    assert "link | B" in text and "Times" not in text and "HYPERLINK" not in text


def test_extract_document_dispatches_legacy_types(monkeypatch):
    ext = ingest.extract_document("bylaws.rtf", rb"{\rtf1 Hello\par world}")
    assert ext.kind == "rtf" and ext.pages_extracted == 1 and "Hello" in ext.full_text
    monkeypatch.setattr(legacy_formats, "xls_sheets", lambda data: [("P&L", [["Year", "Revenue"], ["2025", "1200"]]),
                                                                    ("Empty", [])])
    ext = ingest.extract_document("model.xls", b"")
    assert ext.kind == "xls" and ext.page_count == 2 and "2025 | 1200" in ext.pages[0].text
    assert ext.pages[0].label == "Sheet: P&L"
    bad = ingest.extract_document("broken.doc", b"not an OLE file")
    assert bad.kind == "unsupported" and bad.error.startswith("could not extract")
