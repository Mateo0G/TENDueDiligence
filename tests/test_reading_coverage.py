"""Fact cards read whole documents (READ_VERSION 2); only routine files
are sampled; older cards are re-read only where that changes the reading."""
from app import reading


def _pages(n: int) -> list[dict]:
    return [{"no": i, "label": "", "text": f"page {i} text " * 40, "text_hash": f"h{i}", "is_signature": False}
            for i in range(1, n + 1)]


def _f(name: str, path: str = "") -> dict:
    return {"id": "1", "original_filename": name, "source_path": path}


def test_long_documents_are_read_in_full_and_chunked():
    pages = _pages(144)
    assert len(reading._select_pages(pages, "full")) == 144
    text, n = reading._model_text(_f("deck.pdf"), pages, {}, "full")
    assert n == 144 and "are not shown here" not in text
    assert len(reading._chunks(text)) > 1                       # several cards, merged into one


def test_only_routine_files_are_sampled():
    assert reading.read_mode(_f("Bank Statement Jan 2026.pdf")) == "sample"
    assert reading.read_mode(_f("Certificate of Insurance.pdf")) == "sample"
    assert reading.read_mode(_f("W-9.pdf")) == "sample"
    for name in ("Return Policy July 2026.pdf", "Employee Handbook.pdf", "Product Liability Insurance Policy.pdf",
                 "Brochure.pdf", "Limited Warranty.pdf"):
        assert reading.read_mode(_f(name)) == "full", name
    sampled = reading._select_pages(_pages(40), "sample")
    assert [p["no"] for p in sampled] == [1, 2, 40]


def test_identical_pages_count_as_read():
    seen = {}
    reading._model_text(_f("a.pdf"), _pages(3), seen, "full")
    text, n = reading._model_text(_f("b.pdf"), _pages(3), seen, "full")
    assert n == 3 and "read there" in text


def test_which_old_cards_are_re_read():
    old = {"summary": "x"}                                     # no read_version: made before READ_VERSION 2
    new = {"summary": "x", "read_version": reading.READ_VERSION}
    assert reading.card_outdated(old, 80, _f("Merger Agreement.pdf"))
    assert reading.card_outdated(old, 3, _f("Return Policy.pdf"))          # was sampled, now read in full
    assert not reading.card_outdated(old, 12, _f("Offer Letter.pdf"))      # was already read in full
    assert not reading.card_outdated(old, 80, _f("Bank Statement 2025.pdf"))  # still routine
    assert not reading.card_outdated(new, 80, _f("Merger Agreement.pdf"))
    unread_doc = {"original_filename": "Bylaws.doc", "digest": {"fallback": True, "extraction_error": "unsupported"}}
    assert reading.needs_reread(unread_doc)
    assert not reading.needs_reread({"original_filename": "scan.pdf", "digest": {"fallback": True}})
    assert not reading.needs_reread({"original_filename": "x.pdf", "digest": {"duplicate_of": "2"}})
    assert reading.needs_reread({"original_filename": "Plan.pdf", "source_path": "",
                                 "digest": {"pages_total": 59, "fact_card": old}})
"""Reading coverage: pages identical to one read in another file count as
read; substantive agreements are never sampled as routine; files whose
reading now covers more are re-read."""
from app import reading


def _f(name):
    return {"original_filename": name, "source_path": f"Room/{name}"}


def test_old_cards_count_identical_pages_as_read():
    d = {"pages_read": 4, "pages_extracted": 11, "pages_total": 11, "read_mode": "full", "fact_card": {}}
    assert reading.pages_covered(d) == 11
    assert reading.pages_covered({**d, "fact_card": {"read_version": reading.READ_VERSION}}) == 4
    assert reading.pages_covered({**d, "read_mode": "sample"}) == 4
    assert reading.pages_covered({}) is None


def test_substantive_agreements_are_read_in_full():
    assert reading.read_mode(_f("Employee NDA and CIIAA (J. Doe) Signed.pdf")) == "full"
    assert reading.read_mode(_f("Mutual NDA Acme.pdf")) == "sample"
    assert reading.read_mode(_f("Bank Statement March.pdf")) == "sample"


def test_files_read_more_now_are_reread():
    new = {"read_version": reading.READ_VERSION}
    sampled = {"pages_read": 4, "pages_extracted": 9, "pages_total": 9, "read_mode": "sample", "fact_card": new}
    assert reading.needs_reread({**_f("Employee NDA and CIIAA.pdf"), "digest": sampled})
    assert not reading.needs_reread({**_f("Mutual NDA Acme.pdf"), "digest": sampled})
    capped = {"pages_read": 401, "pages_extracted": 433, "pages_total": 433, "read_mode": "full", "fact_card": new}
    assert reading.needs_reread({**_f("2024 Tax Return.pdf"), "digest": capped})
    full = {**capped, "pages_read": 433}
    assert not reading.needs_reread({**_f("2024 Tax Return.pdf"), "digest": full})
