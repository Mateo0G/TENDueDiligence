"""Supersession marks: a restart regroups from scratch, and a file that is
current in any family is never superseded (no cycles)."""
from types import SimpleNamespace

from app import repo, supersession


def test_stale_marks_cleared_and_no_cycles(monkeypatch):
    writes = {}
    monkeypatch.setattr(repo, "set_file_digest", lambda fid, d: writes.__setitem__(fid, d))
    index = {
        1: {"id": "a", "original_filename": "cap_export.xlsx", "digest": {"title": "x", "superseded_by": "cap_dl.xlsx"}},
        2: {"id": "b", "original_filename": "cap_dl.xlsx", "digest": {"title": "y"}},
        3: {"id": "c", "original_filename": "ledger.xlsx", "digest": {"title": "z", "superseded_by": "old.xlsx",
                                                                      "family": "old"}},
    }
    fam = lambda name, members, current: SimpleNamespace(name=name, member_docs=members, current_doc=current,
                                                         history="", authoritative_doc=None)
    # The model puts the two cap tables in two families with opposite currents.
    out = supersession.apply_families(index, [fam("cap A", [1, 2], 1), fam("cap B", [2, 1], 2)])
    assert "superseded_by" not in index[1]["digest"] and "superseded_by" not in index[2]["digest"]
    assert index[1]["digest"]["is_current"] and index[2]["digest"]["is_current"]
    assert "superseded_by" not in index[3]["digest"] and "family" not in index[3]["digest"]  # stale mark gone
    assert out["superseded"] == 0 and set(writes) == {"a", "b", "c"}
