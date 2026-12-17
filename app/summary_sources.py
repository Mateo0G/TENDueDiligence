"""Executive summary built from the finished sections (2.9), traceable.

The summary call gets every drafted section in full (each labelled
[S:<section_key>], capped per section) plus the headline facts with ids:
computed spreadsheet facts [C<n>], ledger / required-metric values
[L<n>] and governance roles from the register [R<n>]. It ends every
sentence that states a fact with its ids in double brackets, e.g.
"... $256,500 at June 30 [[L3,S:financial.historical]]".

`strip_markers` removes the markers before the blocks are saved and
returns, per sentence, the ids it cited -- stored in the section's meta
(`source_fact_ids`), never in the .docx. Factual sentences without ids are
listed as `untraced`.
"""
import re

from app import industry_modules, required_metrics, rosters

SECTION_CAP = 6_000           # characters of one section's full text
TOTAL_CAP = 170_000           # all sections together (~45k tokens)
_MARK = re.compile(r"\s*\[\[([^\[\]]{1,200})\]\]")
_FACTUAL = re.compile(r"\d|\$|%")


def headline_facts(job: dict) -> list[tuple[str, str]]:
    """[(id, fact)] for the summary prompt."""
    sf = job.get("structured_facts") or {}
    out = [(f"C{n}", f) for n, f in enumerate(sf.get("facts") or [], 1)]
    led = sf.get("ledger")
    seen = set()
    n = 0
    for m in required_metrics.metrics_for("executive_summary", industry_modules.active(job)):
        for f in required_metrics.matches(m, led):
            key = (f["subject"], f["attribute"], f["value"])
            if key in seen:
                continue
            seen.add(key)
            n += 1
            out.append((f"L{n}", f"{f['subject']} {f['attribute']}: {f['value']}"
                        + (f" (as of {f['as_of']})" if f["as_of"] else "") + f" [per {f['source']}]"
                        + (" UNRESOLVED" if f["status"] == "unresolved" else "")))
    reg = (job.get("rosters") or {}).get("register") or {}
    k = 0
    for p in reg.get("people") or []:
        gov = [r for r in p["roles"] if rosters.GOVERNANCE.search(r["role"])]
        if gov:
            k += 1
            out.append((f"R{k}", f"{p['name']}: {gov[0]['role']} ({gov[0]['source']})"))
    return out


def render_headline_facts(facts: list[tuple[str, str]]) -> str:
    if not facts:
        return ""
    return "\n".join(["### Headline facts (cite their ids)"] + [f"[{i}] {f}" for i, f in facts])


def section_block(key: str, title: str, text: str) -> str:
    if len(text) > SECTION_CAP:
        text = text[:SECTION_CAP] + " [...]"
    return f"[S:{key}] {title}\n{text.strip()}"


INSTRUCTION = (
    "Write the summary from the drafted reports above (full text, labelled [S:<key>]) and the headline facts "
    "(labelled [C..], [L..], [R..]); do not introduce figures that appear in neither. Every figure must match "
    "them exactly. End each sentence that states a fact with the ids it rests on in double brackets, e.g. "
    "\"... the conversion price is $X [[C4,S:financial.proforma]].\" The brackets are removed before the report "
    "is printed. 1-3 dense paragraphs per subsection."
)


def _split_sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?\]])\s+(?=[A-Z*\"(])", text) if s.strip()]


def _strip_text(text: str, sources: list[dict]) -> str:
    out = []
    for sent in _split_sentences(text):
        ids = []
        for m in _MARK.finditer(sent):
            ids += [x.strip() for x in m.group(1).split(",") if x.strip()]
        clean = _MARK.sub("", sent).strip()
        # "... [[L3]]." leaves "... ." -- close the gap before punctuation
        clean = re.sub(r"\s+([.;:,!?])", r"\1", clean)
        if ids or _FACTUAL.search(clean):
            sources.append({"sentence": clean[:300], "ids": ids})
        out.append(clean)
    return " ".join(out)


def strip_markers(blocks: list[dict]) -> tuple[list[dict], list[dict]]:
    """(blocks without [[...]] markers, [{sentence, ids}])."""
    sources: list[dict] = []
    out = []
    for b in blocks:
        b = dict(b)
        t = b.get("type")
        if t in ("paragraph", "callout", "note") and b.get("text"):
            b["text"] = _strip_text(b["text"], sources)
        elif t == "bullets":
            b["items"] = [_strip_text(i, sources) for i in b.get("items") or []]
        elif t == "table":
            b["rows"] = [[_MARK.sub("", c).strip() for c in row] for row in b.get("rows") or []]
        elif t == "heading" and b.get("text"):
            b["text"] = _MARK.sub("", b["text"]).strip()
        out.append(b)
    return out, sources


def untraced(sources: list[dict]) -> list[str]:
    return [s["sentence"] for s in sources if not s["ids"]]
