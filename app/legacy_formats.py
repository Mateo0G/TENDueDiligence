"""Text from legacy Office files and RTF, so every file in a data room is
read: Word 97-2003 (.doc), PowerPoint 97-2003 (.ppt), Excel 97-2003 (.xls)
and Rich Text (.rtf). Pure Python (olefile, xlrd).

.doc: the text is assembled from the document's piece table (the CLX in
the table stream), which is how Word itself finds the characters -- field
codes are dropped and their displayed results kept. .ppt: every text atom
in the "PowerPoint Document" stream, split into slides at each slide
marker. If a file's structure can't be parsed, the longest runs of
readable text are recovered instead, and the caller marks the file so.
"""
import io
import re
import struct

_FC_CLX = 0x01A2          # FibRgFcLcb97.fcClx / lcbClx offsets in the FIB
_PRINTABLE = re.compile(r"[\t\n\r\x20-\x7e\u00a0-\u024f\u2010-\u2027\u2030-\u20ac]{6,}")


# --------------------------------------------------------------------- doc --

def _clean_word_text(text: str) -> str:
    # Fields: \x13 instruction \x14 result \x15 -> keep the result only.
    out, depth_skip = [], []
    for ch in text:
        if ch == "\x13":
            depth_skip.append(True)
        elif ch == "\x14":
            if depth_skip:
                depth_skip[-1] = False
        elif ch == "\x15":
            if depth_skip:
                depth_skip.pop()
        elif not (depth_skip and depth_skip[-1]):
            out.append(ch)
    text = "".join(out)
    text = text.replace("\r\x07", "\n").replace("\x07", " | ").replace("\r", "\n").replace("\x0b", "\n")
    text = text.replace("\x0c", "\n\n").replace("\x1e", "-").replace("\x1f", "")
    text = re.sub(r"[\x00-\x08\x0e-\x1f]", "", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def doc_text_from_streams(word: bytes, table: bytes) -> str:
    """The document's text via the piece table. Raises ValueError if the
    streams don't hold a Word 97+ piece table."""
    if len(word) < _FC_CLX + 8:
        raise ValueError("WordDocument stream too short")
    fc_clx, lcb_clx = struct.unpack_from("<II", word, _FC_CLX)
    if not lcb_clx or fc_clx + lcb_clx > len(table):
        raise ValueError("no piece table")
    clx = table[fc_clx:fc_clx + lcb_clx]
    i = 0
    while i < len(clx) and clx[i] == 0x01:            # Prc: skip property modifiers
        i += 3 + struct.unpack_from("<H", clx, i + 1)[0]
    if i >= len(clx) or clx[i] != 0x02:
        raise ValueError("no Pcdt in CLX")
    lcb = struct.unpack_from("<I", clx, i + 1)[0]
    plc = clx[i + 5:i + 5 + lcb]
    n = (lcb - 4) // 12
    if n <= 0:
        raise ValueError("empty piece table")
    cps = struct.unpack_from(f"<{n + 1}I", plc, 0)
    parts = []
    for k in range(n):
        fc_raw = struct.unpack_from("<I", plc, 4 * (n + 1) + 8 * k + 2)[0]
        count = cps[k + 1] - cps[k]
        if count <= 0:
            continue
        if fc_raw & 0x40000000:                          # compressed: 8-bit cp1252
            start = (fc_raw & 0x3FFFFFFF) // 2
            parts.append(word[start:start + count].decode("cp1252", errors="replace"))
        else:
            start = fc_raw & 0x3FFFFFFF
            parts.append(word[start:start + 2 * count].decode("utf-16-le", errors="replace"))
    return _clean_word_text("".join(parts))


def _readable_runs(data: bytes) -> str:
    """Last resort: the readable text runs in a binary stream (UTF-16 and
    8-bit), longest documents first."""
    u16 = _PRINTABLE.findall(data.decode("utf-16-le", errors="ignore"))
    b8 = _PRINTABLE.findall(data.decode("cp1252", errors="ignore"))
    runs = u16 if sum(map(len, u16)) >= sum(map(len, b8)) else b8
    return "\n".join(r.strip() for r in runs if r.strip())


def doc_text(data: bytes) -> tuple[str, bool]:
    """(text, exact): exact is False when only readable runs were found."""
    import olefile

    ole = olefile.OleFileIO(io.BytesIO(data))
    try:
        word = ole.openstream("WordDocument").read()
        flags = struct.unpack_from("<H", word, 0x0A)[0]
        name = "1Table" if flags & 0x0200 else "0Table"
        table = ole.openstream(name).read() if ole.exists(name) else b""
        try:
            return doc_text_from_streams(word, table), True
        except (ValueError, struct.error):
            return _readable_runs(word), False
    finally:
        ole.close()


# --------------------------------------------------------------------- ppt --

_CONTAINER = 0xF
_SLIDE_PERSIST, _TEXT_CHARS, _TEXT_BYTES, _CSTRING = 0x03F3, 0x0FA0, 0x0FA8, 0x0FBA


def ppt_slides_from_stream(stream: bytes) -> list[str]:
    """Slide texts from a "PowerPoint Document" stream: text atoms in
    record order, a new slide at each slide-persist marker."""
    slides, cur = [], []

    def walk(start: int, end: int, depth: int) -> None:
        i = start
        while i + 8 <= end:
            ver_inst, rtype, rlen = struct.unpack_from("<HHI", stream, i)
            body = i + 8
            if body + rlen > end:
                break
            if (ver_inst & 0xF) == _CONTAINER and depth < 12:
                walk(body, body + rlen, depth + 1)
            elif rtype == _SLIDE_PERSIST:
                if cur:
                    slides.append("\n".join(cur))
                    cur.clear()
            elif rtype == _TEXT_CHARS:
                cur.append(stream[body:body + rlen].decode("utf-16-le", errors="replace"))
            elif rtype == _TEXT_BYTES:
                cur.append(stream[body:body + rlen].decode("cp1252", errors="replace"))
            i = body + rlen

    walk(0, len(stream), 0)
    if cur:
        slides.append("\n".join(cur))
    return [re.sub(r"[\r\x0b]", "\n", s).strip() for s in slides if s.strip()]


def ppt_slides(data: bytes) -> list[str]:
    import olefile

    ole = olefile.OleFileIO(io.BytesIO(data))
    try:
        stream = ole.openstream("PowerPoint Document").read()
    finally:
        ole.close()
    return ppt_slides_from_stream(stream) or [_readable_runs(stream)]


# --------------------------------------------------------------------- xls --

def xls_sheets(data: bytes) -> list[tuple[str, list[list[str]]]]:
    import xlrd

    book = xlrd.open_workbook(file_contents=data, on_demand=True)
    out = []
    for sheet in book.sheets():
        rows = []
        for r in range(sheet.nrows):
            row = []
            for c in sheet.row(r):
                v = c.value
                if c.ctype == xlrd.XL_CELL_DATE:
                    try:
                        v = xlrd.xldate.xldate_as_datetime(v, book.datemode).date().isoformat()
                    except Exception:
                        pass
                elif isinstance(v, float) and v.is_integer():
                    v = int(v)
                row.append("" if v is None else str(v).strip())
            rows.append(row)
        out.append((sheet.name, rows))
    return out


# --------------------------------------------------------------------- rtf --

_RTF_SKIP = {"fonttbl", "colortbl", "stylesheet", "info", "pict", "header", "footer", "headerl", "headerr",
             "footerl", "footerr", "listtable", "listoverridetable", "rsidtbl", "generator", "themedata",
             "colorschememapping", "latentstyles", "datastore", "xmlnstbl", "object", "fldinst"}
_RTF_TOKEN = re.compile(r"\\([a-zA-Z]+)(-?\d+)? ?|\\'([0-9a-fA-F]{2})|\\(.)|([{}])|([^\\{}]+)", re.S)


def rtf_text(data: bytes) -> str:
    raw = data.decode("latin-1", errors="replace")
    out: list[str] = []
    stack: list[tuple[bool, int]] = []
    skip, uc, pending_skip = False, 1, 0
    for word, arg, hexc, sym, brace, text in _RTF_TOKEN.findall(raw):
        if brace == "{":
            stack.append((skip, uc))
        elif brace == "}":
            skip, uc = stack.pop() if stack else (False, 1)
        elif sym:
            if sym == "*":
                skip = True
            elif sym in "\\{}" and not skip:
                out.append(sym)
            elif sym == "~" and not skip:
                out.append(" ")
        elif hexc:
            if pending_skip:
                pending_skip -= 1
            elif not skip:
                out.append(bytes([int(hexc, 16)]).decode("cp1252", errors="replace"))
        elif word:
            if word in _RTF_SKIP:
                skip = True
            elif word == "uc":
                uc = int(arg or 1)
            elif skip:
                continue
            elif word == "u":
                n = int(arg or 0)
                out.append(chr(n + 65536 if n < 0 else n))
                pending_skip = uc
            elif word in ("par", "line", "sect", "page"):
                out.append("\n")
            elif word == "row":
                out.append("\n")
            elif word in ("tab", "cell"):
                out.append(" | " if word == "cell" else "\t")
        elif text and not skip:
            text = text.replace("\r", "").replace("\n", "")
            if pending_skip:
                drop = min(pending_skip, len(text))
                text, pending_skip = text[drop:], pending_skip - drop
            out.append(text)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+\n", "\n", "".join(out))).strip()
