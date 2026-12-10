"""Recency / update awareness (2.7). Synthetic registry entries only."""
import datetime as dt

from app import doc_registry as reg


def _d(days_ago: int) -> str:
    return (dt.date.today() - dt.timedelta(days=days_ago)).isoformat()
from app.sections_spec import INTRO, SPEC_BY_TASK_KEY


def _e(path, doc_date, added=None, doc_type="agreement", status="executed"):
    return {"path": path, "doc_date": doc_date, "added_date": added or _d(5), "doc_type": doc_type, "title": "",
            "execution_status": status}


def test_update_window_recent_later_batch_and_responses():
    entries = [
        _e("old_agreement.pdf", _d(400)),
        _e("new_consent.pdf", _d(30)),
        _e("newest_model.xlsx", _d(10), doc_type="financial model"),
        _e("company_response.pdf", _d(200), doc_type="company response letter"),
        _e("late_upload.pdf", _d(900), added=_d(1)),
        _e("old_version.pdf", _d(11), status="superseded"),
        _e("future_plan.pdf", (dt.date.today() + dt.timedelta(days=90)).isoformat()),
    ]
    out = reg.update_window(entries, days=30)
    paths = [e["path"] for e in out]
    assert paths[0] == "newest_model.xlsx"
    assert "new_consent.pdf" in paths and "company_response.pdf" in paths and "late_upload.pdf" in paths
    assert "old_agreement.pdf" not in paths and "old_version.pdf" not in paths and "future_plan.pdf" not in paths
    text = reg.render_update_window(out)
    assert text.startswith("### Latest-update documents") and "If it closes an issue, say so" in text


def test_executive_summary_opens_with_update_paragraph():
    spec = SPEC_BY_TASK_KEY["executive_summary"]
    assert spec.subs[0] == INTRO and spec.produces_intro()
