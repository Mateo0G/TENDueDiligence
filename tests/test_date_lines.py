"""Blank date lines: a document signed with its date left blank is shown
with that flag, never silently dated from its file name."""
from app.date_lines import blank_date_line, shown_date


def test_blank_date_lines_are_found():
    assert blank_date_line("ACTION BY SOLE INCORPORATOR\nSeptember [__], 2021\nIn accordance") == "September [__], 2021"
    assert blank_date_line("BYLAWS OF ACME, INC.\n\nAdopted _____________ 2021") == "Adopted _____________"
    assert blank_date_line("PROMISSORY NOTE\nJuly __, 2022") == "July __, 2022"
    assert blank_date_line("WARRANT\nDated as of _______") == "Dated as of _______"


def test_filled_dates_and_late_blanks_are_not_flagged():
    assert blank_date_line("Dated as of September 17, 2021. Signature: ________") == ""
    assert blank_date_line("x" * 3_100 + "September [__], 2021") == ""  # only the opening text counts
    assert blank_date_line("") == ""


def test_shown_date_flags_the_blank_line():
    assert shown_date({"document_date": "2021-09-17"}) == "2021-09-17"
    flagged = shown_date({"document_date": "2021-09-17", "date_line_blank": "September [__], 2021"})
    assert flagged.startswith("2021-09-17") and "date line is blank" in flagged
    assert shown_date({"date_line_blank": "Adopted ____"}).startswith("undated")
    assert shown_date({}) == "undated"
