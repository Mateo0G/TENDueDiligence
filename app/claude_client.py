"""Claude API calls for every stage. Request-building is split from
request-sending (`build_*_request` vs. the functions that call the API) so
app/batch_runner.py can submit the same requests through the Batch API.

Cost model (see also app/usage.py, which records every call's real cost):
- Reading (Stage 1) uses the cheap, fast model, several documents a call.
- Every drafting call shares ONE byte-identical prefix -- system prompt +
  the job's evidence (Key Facts, research memo, digest pack) -- with the
  same model, no tools and the same output schema, so the prompt cache
  serves the ~70k-token prefix to all ~24 calls at 0.1x the input price.
  A warm-up call writes it once before the drafting wave starts (parallel
  calls only hit a cache entry that already exists).
- Web search happens once per job (research_market), not in seven
  separate drafting calls that each paid for their own searches.
- Stage 4's ~22 checks are one call.
"""
import json
import logging
import os
import pathlib

import anthropic

from app import model_config, usage
from app.models import (
    DraftingOutput,
    FactCardOutput,
    GapAnalysisOutput,
    KeyFactsOutput,
    MitigationOutput,
    QAAllOutput,
    QAScoreOutput,
)
from app.qa_spec import QASpec

log = logging.getLogger("claude_client")

# Model IDs and prices: app/model_config.py (one place, env-overridable).
DRAFTING_MODEL = model_config.DRAFTING_MODEL
QA_MODEL = model_config.QA_MODEL
GAP_MITIGATION_MODEL = model_config.GAP_MITIGATION_MODEL
KEY_FACTS_MODEL = model_config.KEY_FACTS_MODEL
RESEARCH_MODEL = model_config.RESEARCH_MODEL
READ_MODEL = model_config.READ_MODEL
DRAFTING_EFFORT = os.environ.get("DRAFTING_EFFORT", "medium")
# Sonnet 5 runs adaptive thinking by default; its hidden reasoning was about
# half of all drafting output tokens. A/B on the reference data room (financial_1,
# corp_legal, competition_1): with it off, output tokens fell 50-60% at the
# same visible length and equal-or-better golden facts (11 vs 9, 11 vs 10,
# 3 vs 3) -- so off by default. DRAFTING_THINKING=adaptive turns it back on;
# POST /jobs/{id}/ab-draft compares the two on any job.
DRAFTING_THINKING = os.environ.get("DRAFTING_THINKING", "disabled")

# Drafting through the Message Batches API (half price) is the default;
# DRAFT_BATCH=0 drafts immediately. Batched requests start minutes apart,
# so the shared prefix is cached for 1 hour (writing it costs 2x the input
# price instead of 1.25x; every read is a tenth). Immediate drafting runs
# back to back and keeps the 5-minute TTL.
DRAFT_BATCH = os.environ.get("DRAFT_BATCH", "1") != "0"
CACHE_TTL = {"type": "ephemeral", "ttl": "1h"} if DRAFT_BATCH else {"type": "ephemeral"}


def _client() -> anthropic.Anthropic:
    # Rate limits (429) and overloads (529) during a 24-call drafting wave
    # are retried with backoff by the SDK instead of failing the task.
    return anthropic.Anthropic(max_retries=6)


def _supports_effort(model: str) -> bool:
    return model_config.supports_effort(model)


def _strict_schema(schema):
    """Two fixups Anthropic's output_config needs that Pydantic's
    model_json_schema() doesn't produce: `additionalProperties: false` on
    every object, and `oneOf` (from discriminated unions) rewritten to
    `anyOf` without the `discriminator` key."""
    if isinstance(schema, dict):
        if "oneOf" in schema:
            schema["anyOf"] = schema.pop("oneOf")
            schema.pop("discriminator", None)
        if schema.get("type") == "object" and "additionalProperties" not in schema:
            schema["additionalProperties"] = False
        for value in schema.values():
            _strict_schema(value)
    elif isinstance(schema, list):
        for item in schema:
            _strict_schema(item)
    return schema


def _output_config(model_cls, effort: str | None = None, model: str = "") -> dict:
    config = {"format": {"type": "json_schema", "schema": _strict_schema(model_cls.model_json_schema())}}
    if effort and _supports_effort(model):
        config["effort"] = effort
    return config


def _create(client, purpose: str, **params):
    """Streams (the SDK refuses non-streaming calls at high max_tokens) and
    records the call's usage/cost against the current task. The budget
    guard refuses a call that could take the job past the hard limit."""
    usage.check_budget(purpose, params)
    with client.messages.stream(**params) as stream:
        response = stream.get_final_message()
    usage.record(purpose, params["model"], response)
    return response


def parse_structured_response(response, model_cls):
    if response.stop_reason == "max_tokens":
        raise RuntimeError(
            "Claude's response was cut off at the max_tokens limit before it finished "
            "(no complete JSON output) -- raise max_tokens for this call or shorten its input"
        )
    text = [b.text for b in response.content if b.type == "text"][-1]
    return model_cls.model_validate(json.loads(text))


# ---------------------------------------------------------------- reading --

READ_SYSTEM_PROMPT = """\
You read documents from a startup's due diligence data room for an \
investor-side diligence team and write one fact card per document (or per \
numbered chunk of a long document), so the report writers can work from \
your cards instead of the documents.

Rules:
- Quote figures, dates, names, titles, share counts, prices and terms exactly \
as written. Never infer or estimate anything the text does not say.
- End every list item with its page reference in parentheses, e.g. \
"Conversion price $0.842 per share (p. 3)". Pages are marked [page N].
- A page marked as identical to another document's page was read there; do \
not guess its content.
- executed: "true" only if the signature pages show signatures, e-signature \
marks (DocuSign/Carta envelope IDs, "/s/") or the text says it was signed; \
"false" for drafts, forms and unsigned copies; "unclear" otherwise.
- Describe products and technology exactly as the document does (do not \
substitute a familiar-sounding description the document does not use).
- people: every person named, with role as this document states it (and dates -- e.g. "advisory board member until <date>", never upgrade an advisor to a director), prior employers from bios/resumes, equity (shares, options, strike, vesting) and compensation as stated -- so conflicts of interest and competitor backgrounds can be found across documents.
- agreements: every agreement, engagement, order or letter this document evidences: counterparty, type, date, fee/economics, executed.
- performance_metrics: measured performance or test figures (e.g. accuracy, precision, yield, failure rate, efficiency, sensitivity) with the sample, material or test condition and n.
- ip_events: every patent/application number with each event (filed, assignment executed, assignment recorded, published), date and reel/frame.
- instrument_state: for agreements and instruments, executed / partially_signed / unsigned / draft / form, from the signature pages and markings.
- ledger_facts: the material values, one string each: "subject | attribute | value | as of" -- subject "the company" for the company itself; attribute a short lowercase noun phrase, worded the same way for the same kind of value in every document; value as written with its page; as of = the date the value is current as of (e.g. a balance-sheet date, not the print date), "" if none. Importance 5: up to 15 items; 4: up to 8; 3: up to 3; 2 or below: at most 1.
- open_items: one string each, "status | item (raised by)": each question, request, deficiency or follow-up the document raises ("raised"), reports progress on ("in_progress"), or answers ("resolved" -- a response letter, a filing, a certificate, a signed document that closes an earlier gap).

Importance (1-5) and depth:
5 = core: financing documents (term sheets, notes, SAFEs, warrants, \
subscription/purchase agreements, investors' rights / side letters), cap \
table / securities ledger, charter and bylaws, financial statements, \
financial model, key licenses, patent filings and assignments, regulatory \
submissions and agency correspondence, pitch deck / executive summary. \
Up to 25 items per list.
4 = material: executed material contracts, offer letters / employment / \
consulting / invention-assignment agreements, board and stockholder \
consents, valuations (409A), validation / test / study reports, customer \
letters / LOIs, market and pricing studies, project plans. Up to 12.
3 = supporting: minutes, SOPs, investor updates, leases, insurance. Up to 6.
2 = routine: NDAs, forms, certificates, bank statements (record the balance \
and date), invoices. Up to 2.
1 = no substance. Empty lists.

By document type:
- Spreadsheets: for EVERY sheet, the key line items by year (revenue, \
EBITDA, net income, cash, capital needed, headcount) and, for scenario or \
sensitivity tabs, each scenario's name with its revenue, EBITDA and capital \
need -- e.g. "Scenario 'Downside, 18-month delay': final-year revenue $9.2M; \
capital need up to $11.9M (Sheet: Scenarios)". Cap tables: holders, shares, \
% outstanding and fully diluted, option pool.
- Financing documents: amount, price/cap/discount, interest, maturity, \
conversion and anti-dilution terms, investors and amounts, warrants.
- Agreements: parties, date, term, economics, exclusivity, IP ownership, \
termination.
- Employment, offer, consulting, advisor documents: person, title, salary or \
fees, equity (shares, strike, vesting), start date, invention assignment.
- Patent documents: application numbers, titles, filing dates, priority \
claims, assignees, assignment recordation (reel/frame, date).
- Technical, study and regulatory documents: what was tested, how, n, \
results with numbers, dates, agency feedback.

report_tags: commercial, financial, deal_terms, corporate, contracts, team, \
ip, science_tech, manufacturing, regulatory, competition, exit.

Respond with JSON only, matching the schema.
"""


def build_fact_card_request(company_name: str, entries: list) -> dict:
    """entries: (number, dataroom path, heading note, text with [page N]
    markers). One card per entry. Same params for the synchronous call and
    a Message Batch request."""
    parts = [f"Company under diligence: {company_name}\n\nWrite one fact card per numbered document below "
             f"({len(entries)} in total), with its number in `doc`."]
    for n, path, note, text in entries:
        parts.append(f"=== Document {n} ===\nPath: {path}{(' -- ' + note) if note else ''}\n\n{text}")
    return dict(
        model=READ_MODEL,
        **model_config.no_thinking(READ_MODEL),
        max_tokens=32000,
        system=READ_SYSTEM_PROMPT,
        output_config=_output_config(FactCardOutput, "low", READ_MODEL),
        messages=[{"role": "user", "content": "\n\n".join(parts)}],
    )


def read_fact_cards(company_name: str, entries: list) -> FactCardOutput:
    response = _create(_client(), "read", **build_fact_card_request(company_name, entries))
    return parse_structured_response(response, FactCardOutput)


# Message Batches: half price, results usually within minutes (at most 24h).
def submit_batch(requests: list[tuple[str, dict]]) -> str:
    """requests: (custom_id, params). Returns the batch id."""
    batch = _client().messages.batches.create(
        requests=[{"custom_id": cid, "params": params} for cid, params in requests])
    return batch.id


def batch_status(batch_id: str) -> str:
    return _client().messages.batches.retrieve(batch_id).processing_status


def cancel_batch(batch_id: str) -> None:
    try:
        _client().messages.batches.cancel(batch_id)
    except Exception:
        pass


def batch_fact_cards(batch_id: str, model: str = None) -> dict[str, FactCardOutput | None]:
    """custom_id -> parsed cards (None for a request that errored, expired
    or didn't parse). Each succeeded message's usage is recorded at batch
    prices."""
    out = {}
    for item in _client().messages.batches.results(batch_id):
        if item.result.type != "succeeded":
            out[item.custom_id] = None
            continue
        message = item.result.message
        usage.record("read", model or READ_MODEL, message, batch=True)
        try:
            out[item.custom_id] = parse_structured_response(message, FactCardOutput)
        except Exception:
            out[item.custom_id] = None
    return out


def _png_block(png: bytes) -> dict:
    import base64
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                        "data": base64.b64encode(png).decode()}}


def transcribe_page(png: bytes, path: str, page_no: int) -> str:
    """One page OCR could not read reliably, transcribed by the vision model."""
    response = _create(
        _client(), "read_visual",
        model=READ_MODEL,
        **model_config.no_thinking(READ_MODEL),
        max_tokens=4000,
        system="You transcribe one scanned page from a due diligence data room. Output only the page's text, "
               "tables as pipe-separated rows. For signatures write [signed: name if legible] or [signature line "
               "blank]. Do not summarize or add commentary.",
        messages=[{"role": "user", "content": [
            _png_block(png), {"type": "text", "text": f"{path}, page {page_no}. Transcribe it."}]}],
    )
    return "".join(b.text for b in response.content if b.type == "text").strip()


def check_signature_page(png: bytes, path: str, page_no: int) -> str:
    """'yes' / 'no' / 'unclear': is this signature page actually signed?"""
    response = _create(
        _client(), "read_signature",
        model=READ_MODEL,
        **model_config.no_thinking(READ_MODEL),
        max_tokens=20,
        system="You look at one signature page of an agreement. Answer with exactly one word: yes if it carries "
               "signatures (handwritten, pasted image, or e-signature marks), no if the signature lines are blank, "
               "unclear if you cannot tell.",
        messages=[{"role": "user", "content": [
            _png_block(png), {"type": "text", "text": f"{path}, page {page_no}. Is it signed?"}]}],
    )
    word = "".join(b.text for b in response.content if b.type == "text").strip().lower()
    return word if word in ("yes", "no", "unclear") else "unclear"


# -------------------------------------------------------------- key facts --

KEY_FACTS_SYSTEM_PROMPT = """\
You are the lead analyst on a venture due diligence engagement. From the \
evidence pack (a digest of every document in the dataroom), build the Key \
Facts sheet that every section of the report will be written against, so \
that the whole report states the same round size, valuation, share counts, \
dates, people, product description and milestones. Where documents \
disagree, record the conflict and resolve it: prefer the most recent \
document, executed over unsigned, and primary records (charter, executed \
agreements, financial statements, the latest model) over summaries (decks, \
one-pagers). Include every material figure. Figures computed in code are \
given first in the pack and are added to the sheet for you: do not restate \
them, and do not do your own arithmetic for prices, share counts, \
ownership or valuations. Respond with JSON only, matching the schema.
"""


def extract_key_facts(company_name: str, pack_text: str) -> KeyFactsOutput:
    response = _create(
        _client(), "key_facts",
        model=KEY_FACTS_MODEL,
        max_tokens=32000,
        system=KEY_FACTS_SYSTEM_PROMPT,
        output_config=_output_config(KeyFactsOutput, "medium", KEY_FACTS_MODEL),
        **model_config.no_thinking(KEY_FACTS_MODEL),
        messages=[{"role": "user", "content": (
            f"Company under diligence: {company_name}\n\n### Evidence pack\n{pack_text}"
        )}],
    )
    return parse_structured_response(response, KeyFactsOutput)


# --------------------------------------------------------------- research --
#
# Two steps per topic:
# 1. GATHER (reading model + web search, plain "direct" searches, a few per
#    call): returns short evidence notes. Every web_search_tool_result error
#    (invalid_tool_input, max_uses_exceeded, too_many_requests, ...) comes
#    back as content, not an exception -- each one is logged and counted.
# 2. WRITE (drafting model, no tools): the memo section for the topic from
#    the stripped evidence (notes + cited title / URL / snippet), the seed
#    candidates and the companies the data room names. If the searches for
#    a topic failed, candidates are profiled from the data room and general
#    knowledge and each such fact is marked "(unverified)" -- a table is
#    never left empty.
#
# Why: web_search_20260209 defaults to dynamic filtering, i.e. searches run
# inside an auto-provisioned code-execution sandbox; with a 3-search limit,
# over-limit runs ended in code-execution errors that were silently dropped,
# and the model wrote "the tool failed" into the memo (3 searches in 7 calls
# on the Nov 15 run). allowed_callers=["direct"] turns that off.

RESEARCH_GATHER_SYSTEM = """\
You gather public facts for a venture due diligence team using the web_search \
tool. Search first; never answer from memory. Keep every query short -- under \
10 words, one company or one fact per query. Use the full search budget you \
are given: one query per candidate or per angle (funding, product, \
regulatory status, deal value), then follow up on gaps -- stop early only \
when every candidate is covered. After searching, output NOTES \
only: one line per fact, exact figures and dates, each ending with its source \
as [publisher, date, URL]. No analysis, no headings, no commentary about the \
search process.
"""

RESEARCH_WRITE_SYSTEM = """\
You are the market-research analyst on TEN Capital Network's due diligence \
team, writing one section of the research memo the report writers will use \
(they cannot search). Use the search evidence provided; keep every figure \
and its source [publisher, date, URL]. Where the evidence does not cover a \
candidate or fact that matters, use the data-room context and your general \
knowledge and mark each such fact "(unverified)". Never leave a list or \
table empty and never write "not established" -- give the best-supported \
figure or range, marked unverified if it is. Never mention searches, search \
tools, limits or failures. End with a short "Follow-up items" list of \
specific facts to confirm.
"""

# (topic, gather calls [(instruction, seed kind, max searches)], write brief)
RESEARCH_TOPICS = [
    ("competitors",
     [("Direct competitors of {company} among these candidates: product, technology, regulatory or "
       "certification status, funding/ownership, pricing, traction.", "competitors_a", 3),
      ("More direct and adjacent competitors of {company} among these candidates and any important ones they "
       "omit: product, regulatory status, funding/ownership, traction.", "competitors_b", 3)],
     """## Competitors
Profile 8 to 12 direct and adjacent competitors of {company} -- every relevant \
seed candidate and every competitor the data room names. For each: name, HQ, \
founded, ownership / funding / latest valuation, product and how it works \
(technology, inputs, where and how it is used), regulatory or certification status, \
pricing, customers and traction, and how it compares with {company}'s \
product. Note any competitor where {company}'s team previously worked."""),
    ("exits",
     [("Acquisitions of companies comparable to {company} ({industry}): acquirer, "
       "target, date, deal value, target revenue or stage.", "exits_a", 3),
      ("More comparable exits and their values, including these candidates: acquirer, date, value, stage.",
       "exits_b", 3)],
     """## Comparable transactions
At least 7 acquisitions or exits comparable to {company}: acquirer, target, \
date, deal value, the target's revenue or stage at the time, and the \
multiple if known -- in a table. Then, for each plausible exit path \
(strategic acquisition before revenue, after a key product milestone, after commercial \
traction; licensing; PE), the value range the comparables imply."""),
    ("acquirers",
     [("Likely acquirers for {company}: strategy, recent relevant acquisitions with dates and values.",
       "acquirers", 4)],
     """## Potential acquirers
8 to 12 strategic or sponsor buyers for {company}, starting with the relevant \
seed candidates: for each, the rationale (portfolio fit, stated strategy) \
and its relevant acquisitions with dates and values."""),
    ("market",
     [("Market size and growth for {company}'s market ({industry}), the specific segment, pricing and who "
       "pays, and the regulation that shapes the market.", None, 3)],
     """## Market size, pricing and trends
TAM/SAM figures with year and source and growth rates; the size of the \
specific segment {company} sells into; price points and how customers \
pay; the regulation that shapes the market; and the industry \
trends and risks an investor should know."""),
    ("benefit",
     [("Independent evidence -- third-party or peer-reviewed studies, trials, test results, government or "
       "industry data, published customer case studies -- for the main benefit that products like "
       "{company}'s ({industry}) claim for their customers, and any evidence against it.", None, 3)],
     """## Evidence for the claimed customer benefit
State the main benefit {company}'s own materials claim for its customers (an outcome, a saving, a performance or quality gain). Then the independent evidence for and against benefits of that kind -- studies, trials, test results, third-party data, published case studies -- each with source and date, how closely it matches {company}'s product and customers, and what remains unproven. {company}'s own materials are not independent evidence."""),
]
RESEARCH_CACHE_DAYS = int(os.environ.get("RESEARCH_CACHE_DAYS", "30"))
RESEARCH_CONTEXT_CHARS = 14_000


def _search_tool(model: str, max_uses: int) -> dict:
    kind = "web_search_20250305" if model.startswith("claude-haiku-4") else "web_search_20260209"
    # "direct": plain searches -- not dynamic filtering through a code-execution sandbox.
    return {"type": kind, "name": "web_search", "max_uses": int(max_uses), "allowed_callers": ["direct"]}


def _seeds(industries: list[dict], kind: str | None) -> list[str]:
    if not industries or not kind:
        return []
    ind = industries[0]
    if kind.startswith("competitors"):
        names = list(ind.get("competitors") or [])
        half = (len(names) + 1) // 2
        return names[:half] if kind.endswith("_a") else names[half:]
    if kind.startswith("exits"):
        names = list(ind.get("exits") or [])
        return [] if kind.endswith("_a") else names
    return list(ind.get(kind) or [])


def _gather(company_name: str, instruction: str, seeds: list[str], max_uses: int, model: str,
            industry: str = "", extra: str = "") -> dict:
    """One search call. Returns notes, cited evidence, search/error counts."""
    client = _client()
    text = instruction.format(company=company_name, industry=industry or "this space")
    if extra:
        text += " " + extra
    if seeds:
        text += "\nCandidates: " + "; ".join(seeds)
    text += f"\nSearch budget: {int(max_uses)} searches -- use them all."
    messages = [{"role": "user", "content": text}]
    params = dict(model=model, max_tokens=6000, system=RESEARCH_GATHER_SYSTEM,
                  tools=[_search_tool(model, max_uses)], **model_config.no_thinking(model))
    content = []
    for _ in range(4):  # a long server-side search turn can pause: send it back unchanged to continue
        response = _create(client, "research", messages=messages, **params)
        content += list(response.content)
        if response.stop_reason != "pause_turn":
            break
        messages = messages + [{"role": "assistant", "content": response.content}]
    notes, cites, errors, results = [], [], [], 0
    for block in content:
        if block.type == "web_search_tool_result":
            c = block.content
            code = getattr(c, "error_code", None) or (c.get("error_code") if isinstance(c, dict) else None)
            if code:
                errors.append(code)
                log.warning("web search error %s (%s)", code, instruction[:60])
            else:
                results += len(c or [])
        elif block.type == "text":
            notes.append(block.text)
            for ci in getattr(block, "citations", None) or []:
                if getattr(ci, "url", None):
                    cites.append({"url": ci.url, "title": getattr(ci, "title", "") or "",
                                  "snippet": (getattr(ci, "cited_text", "") or "")[:300]})
    searches = sum(1 for b in content if b.type == "server_tool_use")
    return {"notes": "".join(notes).strip(), "cites": cites, "errors": errors, "results": results,
            "searches": searches}


def _write_section(company_name: str, industry: str, brief: str, gathered: list[dict], seeds: list[str],
                   context: str, extra: str = "") -> str:
    evidence = []
    for g in gathered:
        if g["notes"]:
            evidence.append(g["notes"])
        for c in g["cites"]:
            evidence.append(f"- {c['title']} | {c['url']} | {c['snippet']}")
    verified = any(g["results"] for g in gathered)
    prompt = (
        f"Company: {company_name} ({industry or 'see context'}).\n\nWrite this memo section:\n\n"
        f"{brief.format(company=company_name)}\n\n"
        + (f"Also cover: {extra}\n\n" if extra else "")
        + (f"Seed candidates to cover where relevant: {'; '.join(seeds)}\n\n" if seeds else "")
        + "### Search evidence (stripped to notes, title, URL and snippet)\n"
        + ("\n".join(evidence) if evidence else "(no search evidence for this topic -- mark facts unverified)")
        + f"\n\n### What the data room says (company materials and named companies)\n{context[:RESEARCH_CONTEXT_CHARS]}"
    )
    response = _create(
        _client(), "research_synthesis",
        model=DRAFTING_MODEL,
        max_tokens=8000,
        system=RESEARCH_WRITE_SYSTEM,
        messages=[{"role": "user", "content": prompt}],
        **model_config.no_thinking(DRAFTING_MODEL),
    )
    text = "".join(b.text for b in response.content if b.type == "text").strip()
    return text if verified else text + "\n\n(Facts in this section not followed by a source are unverified.)"


def research_market(company_name: str, context: str, profile: dict | None = None) -> dict:
    """The research memo: one section per topic, from the 30-day cache when
    this company was researched (with sources) recently. `profile`
    (app/profile.py) gives the industry and the active industry modules,
    whose research instructions are added to their topics."""
    import concurrent.futures
    import contextvars
    import re as _re

    from app import industry_config, industry_modules, repo

    industries = industry_config.detect(context)
    modules = industry_modules.active({"profile": profile})
    industry = (profile or {}).get("industry") or (industries[0]["label"] if industries else "")
    # v4: industry-neutral topics plus the active modules' additions.
    company_key = (_re.sub(r"[^a-z0-9]+", "", company_name.lower()) + ":v4"
                   + "".join(f"+{m}" for m in modules))
    extras = {topic: industry_modules.research(topic, modules) for topic, _, _ in RESEARCH_TOPICS}

    sections, todo = {}, []
    for topic, calls, brief in RESEARCH_TOPICS:
        cached = repo.get_research_cache(company_key, topic, RESEARCH_CACHE_DAYS)
        if cached:
            sections[topic] = {"memo": cached["memo"], "sources": cached["sources"], "cached": True}
        else:
            todo.append((topic, calls, brief))

    def gather(company, instruction, seeds, max_uses, extra):
        try:
            return _gather(company, instruction, seeds, max_uses, RESEARCH_MODEL, industry, extra)
        except anthropic.APIStatusError as exc:
            log.warning("research call failed: %s", exc)
            return {"notes": "", "cites": [], "errors": [f"api_{exc.status_code}"], "results": 0, "searches": 0}

    jobs = [(topic, n, instr, _seeds(industries, kind), mu)
            for topic, calls, _ in todo for n, (instr, kind, mu) in enumerate(calls)]
    gathered: dict[tuple, dict] = {}
    if jobs:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            futs = {(t, n): pool.submit(contextvars.copy_context().run, gather, company_name, i, s, mu, extras[t])
                    for t, n, i, s, mu in jobs}
            gathered = {k: f.result() for k, f in futs.items()}

    def write(topic, calls, brief):
        g = [gathered[(topic, n)] for n in range(len(calls))]
        seeds = [s for _, kind, _ in calls for s in _seeds(industries, kind)]
        return _write_section(company_name, industry, brief, g, seeds, context, extras[topic]), g

    if todo:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(todo)) as pool:
            futs = {t: pool.submit(contextvars.copy_context().run, write, t, c, b) for t, c, b in todo}
            for topic, fut in futs.items():
                memo, g = fut.result()
                srcs = [{"url": c["url"], "title": c["title"]} for x in g for c in x["cites"]]
                sections[topic] = {"memo": memo, "sources": srcs, "cached": False,
                                   "searches": sum(x["searches"] for x in g),
                                   "errors": [e for x in g for e in x["errors"]]}
                if srcs and any(x["results"] for x in g):  # only sourced research is reused
                    repo.put_research_cache(company_key, topic, memo, srcs)
    memo = "\n\n".join(sections[t]["memo"] for t, _, _ in RESEARCH_TOPICS if sections[t]["memo"])
    if not memo.strip():
        raise RuntimeError("web research produced no memo")
    seen, sources = set(), []
    for t, _, _ in RESEARCH_TOPICS:
        for s in sections[t]["sources"]:
            if s["url"] not in seen:
                seen.add(s["url"])
                sources.append(s)
    return {"memo": memo, "sources": sources, "industry": industry, "modules": list(modules),
            "searches": sum(s.get("searches", 0) for s in sections.values()),
            "search_errors": [e for s in sections.values() for e in s.get("errors", [])],
            "from_cache": sorted(t for t, s in sections.items() if s.get("cached"))}


# --------------------------------------------------------------- drafting --

SYSTEM_PROMPT = """\
You are a senior analyst on TEN Capital Network's Due Diligence Team, writing \
one part of an institutional-quality venture due diligence report for \
investors. The standard is the Team's client-approved reports: precise, \
dense with verified figures, skeptical, and explicit about what is and is \
not established.

How the Team writes:
- Every factual statement is grounded in the dataroom evidence pack, the \
pitch deck, the Key Facts sheet, or the web research memo (cite public \
sources by publisher and date). Use exact figures, dates, names, titles, \
share counts, prices and terms -- "$85,000 of the $350,000 SAFE round is \
funded", not "the round is partly funded". Never invent or estimate a \
number the sources don't support.
- Name the document a fact comes from when it matters, the way the Team \
does: "per the financial model dated <date>", "the signed offer \
letter", "the regulator's meeting minutes of <date>".
- When sources disagree, use the most recent, executed, or most \
authoritative version (as the Key Facts sheet resolves it) and say what \
the other version said if the difference matters to an investor.
- Describe the product, technology, inputs, and business model \
exactly as the company's latest technical documents do. Do not substitute \
a familiar-sounding description (e.g. calling an implanted sensor a \
wearable, or an enterprise license a subscription) unless the documents say so.
- Separate what the company states from what the Team concludes: "The \
Company states...", "The Team considers...". Assessments are the Team's.
- Gaps: when the evidence lacks something that matters to this part's \
conclusion, say so once, in one plain sentence ("The data room contains no \
executed supply agreement."), and make it a follow-up item. Do not list \
everything the data room lacks inside the prose -- the Open Items report \
collects missing documents and figures -- and do not discuss requirements \
that do not apply to this company's business at all. Never pad a gap with \
generic text.
- "Required facts computed from the source spreadsheets" are exact (parsed and \
calculated in code from the cap table, ledger and financial model): state \
the ones relevant to your part with those exact figures, and never call a \
count "evolving" or "not recomputed" when it is listed there. Do not work \
out per-share prices, conversion shares, step-ups, ownership or valuations \
yourself when a computed fact gives them; where none does, quote the \
document's own figure, or show the inputs and call it the Team's estimate.
- Before writing that a document is missing, unsigned or unconfirmed, check \
the evidence pack: every document listed there IS in the data room, with \
its signature status. Never mention search tools, search limits or caps; \
where public information is thin, name the specific follow-up instead.
- Unsigned, draft, or non-binding documents are identified as such.
- Depth: each part states its target length, already scaled to how much \
evidence the data room holds for it; reach it with substance, never with \
padding, and go shorter rather than repeat. Tables are used for anything with several attributes per \
item (rosters, agreements, financials by year, comparables, timelines, \
checklists), and every row is filled from the sources.

The layout lines you are shown describe how the Team usually structures \
each part (callout boxes, tables and their columns, sub-headings). Follow \
that structure where this company's evidence supports it; all content comes \
from this company's sources.

Output format: JSON only, matching the schema. Return one entry in \
`sections` for each section_key you are asked for, and no others. Each \
section is a list of blocks: "paragraph" (narrative); "heading" with level \
3 (a sub-heading inside the subsection) or level 4 (a bold underlined \
run-in label such as "Due Diligence Team Assessment" or "Strengths \
observed:"); "table" (caption may be ""; every row has exactly as many cells \
as headers); "callout" (the shaded Summary of Findings box); "bullets" \
(numbered true for ranked or sequential items); "note" (a small italic \
source line, typically "Source: ..." directly after a table). Inside any \
text you may use **double asterisks** for a short bold lead-in phrase; no \
other markdown. Do not repeat the subsection's own title as a heading -- it \
is added for you.
"""


# General rules for assessments and severities (stage-appropriate gaps,
# company figure first, ...). Part of the cached system prefix.
CALIBRATION_GUIDE = (pathlib.Path(__file__).resolve().parent.parent / "prompts" / "calibration_guide.md"
                     ).read_text(encoding="utf-8")


def drafting_system_blocks(context: str) -> list[dict]:
    """The shared, cached prefix. Must be byte-identical across a job's
    calls -- `context` comes from storage (evidence.drafting_context)."""
    return [
        {"type": "text", "text": SYSTEM_PROMPT + "\n" + CALIBRATION_GUIDE},
        {"type": "text", "text": context, "cache_control": CACHE_TTL},
    ]


def _drafting_params(context: str, thinking: str | None = None) -> dict:
    # Identical for every drafting call and the warm-up, so they all share
    # one cache entry: same model, same system blocks, no tools, the same
    # schema (section keys are checked in code, not pinned in the schema),
    # the same thinking setting.
    params = dict(
        model=DRAFTING_MODEL,
        system=drafting_system_blocks(context),
        output_config=_output_config(DraftingOutput, DRAFTING_EFFORT, DRAFTING_MODEL),
    )
    if (thinking or DRAFTING_THINKING) == "disabled" and model_config.supports_disabled_thinking(DRAFTING_MODEL):
        params["thinking"] = {"type": "disabled"}
    return params


def drafting_max_tokens(target_words: int, thinking: str | None = None) -> int:
    """Output ceiling for one drafting call: the parts' reference length in
    words, as JSON blocks (~2 tokens a word), plus room for reasoning when
    it is on. A ceiling, not a target -- generous enough never to cut a
    complete answer off."""
    room = 0 if (thinking or DRAFTING_THINKING) == "disabled" else 20_000
    return int(min(max(target_words * 3 + 6_000 + room, 12_000), 48_000))


def build_drafting_request(spec, company_name: str, context: str, user_content: str,
                           target_words: int = 4_000, thinking: str | None = None) -> dict:
    """kwargs for client.messages.create(**kwargs) or a Batch request."""
    return dict(
        max_tokens=drafting_max_tokens(target_words, thinking),
        messages=[{"role": "user", "content": user_content}],
        **_drafting_params(context, thinking),
    )


def draft_section(spec, company_name: str, context: str, user_content: str, target_words: int = 4_000,
                  thinking: str | None = None, purpose: str | None = None):
    params = build_drafting_request(spec, company_name, context, user_content, target_words, thinking)
    response = _create(_client(), purpose or f"draft:{spec.task_key}", **params)
    return parse_structured_response(response, DraftingOutput)


def submit_drafting_batch(spec, company_name: str, context: str, user_content: str, target_words: int = 4_000,
                          thinking: str | None = None, purpose: str | None = None) -> str:
    """One drafting request as a Message Batch (half price). Returns the
    batch id; collect with batch_drafting_output."""
    params = build_drafting_request(spec, company_name, context, user_content, target_words, thinking)
    usage.check_budget(purpose or f"draft:{spec.task_key}", params)
    return submit_batch([(spec.task_key, params)])


def submit_drafting_group(requests: list[tuple[str, dict]]) -> str:
    """Several drafting requests (task_key, build_drafting_request kwargs)
    as ONE batch, so they share the cached prefix. Refused when their
    estimated batch cost would pass the per-report limit."""
    est = sum(usage.estimate_call(p) for _, p in requests) * model_config.BATCH_DISCOUNT
    usage.check_budget_amount("draft:batch_group", est)
    return submit_batch(requests)


def batch_cache_hits(batch_id: str) -> dict[str, bool]:
    """custom_id -> whether that answer read the prompt cache, for an
    ended batch. Records no usage (each part's task records its own)."""
    out = {}
    for item in _client().messages.batches.results(batch_id):
        msg = item.result.message if item.result.type == "succeeded" else None
        out[item.custom_id] = bool(msg is not None and (getattr(msg.usage, "cache_read_input_tokens", 0) or 0) > 0)
    return out


def batch_drafting_output(batch_id: str, purpose: str, custom_id: str | None = None):
    """(parsed drafting output or None, whether the answer read the prompt
    cache) for one request of an ended batch (`custom_id`, or the only
    one). None when the request errored, expired, stopped early or did not
    parse (the caller then drafts immediately). Usage is recorded at batch
    prices."""
    for item in _client().messages.batches.results(batch_id):
        if custom_id is not None and item.custom_id != custom_id:
            continue
        if item.result.type != "succeeded":
            log.warning("drafting batch %s: request %s %s", batch_id, item.custom_id, item.result.type)
            return None, False
        message = item.result.message
        usage.record(purpose, DRAFTING_MODEL, message, batch=True)
        hit = (getattr(message.usage, "cache_read_input_tokens", 0) or 0) > 0
        if message.stop_reason != "end_turn":
            log.warning("drafting batch %s stopped with %s", batch_id, message.stop_reason)
            return None, hit
        try:
            return parse_structured_response(message, DraftingOutput), hit
        except Exception as exc:
            log.warning("drafting batch %s did not parse: %s", batch_id, exc)
            return None, hit
    return None, False


def draft_section_raw(spec, company_name: str, context: str, user_content: str, target_words: int,
                      thinking: str, purpose: str):
    """For the A/B comparison: the parsed output plus the raw response
    (usage, content block types)."""
    params = build_drafting_request(spec, company_name, context, user_content, target_words, thinking)
    response = _create(_client(), purpose, **params)
    return parse_structured_response(response, DraftingOutput), response


def warm_drafting_cache(context: str) -> None:
    """Write the shared prefix to the prompt cache once, so the parallel
    drafting calls that follow all read it instead of each writing it."""
    _create(
        _client(), "cache_warmup",
        max_tokens=16,
        messages=[{"role": "user", "content": "Cache warm-up only; no answer is needed."}],
        **_drafting_params(context),
    )


# --------------------------------------------------------------------- QA --

QA_SYSTEM_PROMPT = """\
You are an independent due-diligence QA reviewer auditing a due diligence \
report prepared by another analyst, together with the source dataroom the \
report was built from (condensed as a Key Facts sheet plus a digest of \
every document).

Be skeptical and specific: cite what you actually found (or didn't find) \
in the report and dataroom evidence provided, rather than general \
commentary. Where the source material genuinely doesn't address something, \
say so plainly rather than inferring or guessing.

Respond with JSON only, matching the required schema exactly. Every score \
in this system is on a "higher is better" scale -- including any red-flag \
score, where a higher number means fewer red flags were found, never the \
reverse.
"""


def _qa_system_blocks(report_text: str, dataroom_text: str) -> list[dict]:
    return [
        {"type": "text", "text": QA_SYSTEM_PROMPT},
        {"type": "text", "text": (
            f"### Compiled due diligence report\n{report_text}\n\n"
            f"### Dataroom evidence\n{dataroom_text or '(no dataroom documents were uploaded)'}"
        )},
    ]


def score_all_assessments(specs: list[QASpec], company_name: str, report_text: str,
                          dataroom_text: str) -> QAAllOutput:
    checks = []
    for s in specs:
        scale = f"score on {s.scale}" if s.has_score else "no numeric score -- score must be null"
        checks.append(f"- task_key \"{s.task_key}\" -- {s.assessment_name} ({scale}): "
                      f"{s.instruction.format(company=company_name)}")
    config = _output_config(QAAllOutput, "low", QA_MODEL)
    item = config["format"]["schema"]["$defs"]["QAAssessment"]["properties"]["task_key"]
    item["enum"] = [s.task_key for s in specs]
    response = _create(
        _client(), "qa_all",
        model=QA_MODEL,
        **model_config.no_thinking(QA_MODEL),
        max_tokens=48000,
        system=_qa_system_blocks(report_text, dataroom_text),
        output_config=config,
        messages=[{"role": "user", "content": (
            f"Run every one of the following {len(specs)} checks on the {company_name} report and return one "
            f"entry per check in `assessments`. For each: a 2-4 sentence summary and 3-8 specific findings.\n\n"
            + "\n".join(checks)
        )}],
    )
    return parse_structured_response(response, QAAllOutput)


def build_qa_request(spec: QASpec, company_name: str, report_text: str, dataroom_text: str) -> dict:
    """Single-check request -- used by app/batch_runner.py and by the
    legacy per-check qa_score task."""
    scale_note = (f"Score scale for this check: {spec.scale}." if spec.has_score
                  else "This check does not produce a numeric score -- leave `score` null.")
    return dict(
        model=QA_MODEL,
        max_tokens=32000,
        system=_qa_system_blocks(report_text, dataroom_text),
        output_config=_output_config(QAScoreOutput, "medium", QA_MODEL),
        messages=[{"role": "user", "content": f"{spec.instruction.format(company=company_name)}\n\n{scale_note}"}],
    )


def score_assessment(spec: QASpec, company_name: str, report_text: str, dataroom_text: str) -> QAScoreOutput:
    response = _create(_client(), f"qa:{spec.task_key}", **build_qa_request(spec, company_name, report_text, dataroom_text))
    return parse_structured_response(response, QAScoreOutput)


# ------------------------------------------------------ document families --

class _Family(__import__("pydantic").BaseModel):
    name: str
    member_docs: list[int]
    current_doc: int
    authoritative_doc: int
    history: str


class _Families(__import__("pydantic").BaseModel):
    families: list[_Family]


FAMILIES_SYSTEM = """\
You organize a startup data room's documents into FAMILIES: versions of the \
same instrument that supersede one another. Examples: an equity incentive \
plan and its amendments; a certificate of incorporation and its amended and \
restated versions (and certified copies of them); successive cap tables or \
securities ledgers; successive versions of the financial model, budget or \
pitch deck; an offer letter and later salary or equity adjustments for the \
SAME person; an agreement and its amendments.

Rules:
- Only group versions of the same instrument. Different people's offer \
letters, different investors' notes, or different board consents are NOT one \
family.
- Order members oldest to newest by effective date; current_doc is the one in \
force now (latest effective version, executed over draft).
- authoritative_doc: a government-certified copy (Secretary of State \
certified copy, USPTO record, SEC filing) in the family that proves filing \
status, else 0.
- history: one sentence giving what changed, with figures and dates, e.g. \
"Pool increased from 1,333,333 to 1,878,661 shares by the 2024 amendment; \
Third A&R certificate filed August 15, 2025 per the certified Delaware copy."
- Omit documents that have no other version. Respond with JSON only.
"""


def group_document_families(company_name: str, lines: list[str]) -> list:
    """lines: "n | path | type | title | date | status | parties"."""
    response = _create(
        _client(), "supersession",
        model=READ_MODEL,
        **model_config.no_thinking(READ_MODEL),
        max_tokens=8000,
        system=FAMILIES_SYSTEM,
        output_config=_output_config(_Families, None, READ_MODEL),
        messages=[{"role": "user", "content": (
            f"Company: {company_name}. Documents (number | path | type | title | date | signature status | "
            f"parties):\n" + "\n".join(lines))}],
    )
    return parse_structured_response(response, _Families).families


# ------------------------------------------------------- consistency claims --

class _Claim(__import__("pydantic").BaseModel):
    id: str
    subject: str
    attribute: str
    value: str
    as_of: str


class _Claims(__import__("pydantic").BaseModel):
    claims: list[_Claim]


def extract_claims(company_name: str, lines: list[tuple[str, str]]) -> list[_Claim]:
    """One reading-model call: the atomic factual claims (figures, dates,
    counts, prices, roles, document status) in each numbered line."""
    response = _create(
        _client(), "consistency_claims",
        model=READ_MODEL,
        **model_config.no_thinking(READ_MODEL),
        max_tokens=16000,
        system=("You extract atomic factual claims from lines of a due diligence report so they can be compared "
                "across sections. For each line, return every claim of a specific figure, date, count, price, "
                "percentage, person's role or document status: id (the line's id), subject (\"the company\" for "
                "the company itself; otherwise the person, instrument, document, product or program), attribute "
                "(a short lowercase noun phrase, worded the same way every time for the same kind of value, e.g. "
                "\"cash balance\", \"price per share\", \"fully diluted shares\", \"role\", \"filing date\", "
                "\"signature status\"), value (as written, with units), as_of (the date or period the value refers "
                "to, e.g. \"June 30, 2026\" or \"FY2027\" or a scenario name; \"\" if none). Skip opinions and "
                "generic statements. "
                "JSON only."),
        output_config=_output_config(_Claims, None, READ_MODEL),
        messages=[{"role": "user", "content": f"Company: {company_name}.\n\n"
                   + "\n".join(f"[{i}] {t}" for i, t in lines)}],
    )
    return parse_structured_response(response, _Claims).claims


# ------------------------------------------------------------ issue tracker --

class _ItemMatch(__import__("pydantic").BaseModel):
    issue: int
    reason: str
    answer: str


class _ItemMatches(__import__("pydantic").BaseModel):
    matches: list[_ItemMatch]


def match_open_items(company_name: str, issues: list[tuple[int, str, list[str]]]) -> list[_ItemMatch]:
    """One reading-model call per batch of issues: for each raised question
    or open item, which of its few candidate answers (pre-selected in
    Python by shared subject words and date order) actually answers it?"""
    blocks = []
    for n, text, cands in issues:
        blocks.append(f"Issue {n}: {text}\n" + "\n".join(f"  {chr(97 + i)}) {c}" for i, c in enumerate(cands))
                      + "\n  none) none of these answers it")
    response = _create(
        _client(), "issue_tracker",
        model=READ_MODEL,
        **model_config.no_thinking(READ_MODEL),
        max_tokens=6000,
        system=("You track open items in a company's due diligence data room. Each issue (a question, request or "
                "open item raised in a document, with its date and source) is followed by a few candidate items "
                "from documents dated on or after it (date | source | status | item), shortlisted only because "
                "they share some words -- most are NOT answers. For every issue return: `reason`, one short "
                "sentence on whether a candidate responds to this exact issue; `answer`, the letter of the "
                "candidate that answers it, provides what was asked, or reports progress on that same item, "
                "or \"none\". Sharing a topic, a product, a study or a figure is not enough; a different task "
                "or a parallel open item is \"none\". If several answer it, pick the latest. JSON only."),
        output_config=_output_config(_ItemMatches, None, READ_MODEL),
        messages=[{"role": "user", "content": f"Company: {company_name}.\n\n" + "\n\n".join(blocks)}],
    )
    return parse_structured_response(response, _ItemMatches).matches


# ------------------------------------------------------- company profile --

class _ModulePick(__import__("pydantic").BaseModel):
    name: str
    evidence: str


class _Profile(__import__("pydantic").BaseModel):
    industry: str
    business_model: str
    stage: str
    regulated_by: list[str]
    modules: list[_ModulePick]


def company_profile(company_name: str, context: str, modules: dict[str, str]) -> _Profile:
    """One reading-model call: what kind of company this is, from its own
    documents, and which optional industry modules apply."""
    listing = "\n".join(f"- {name}: {desc}" for name, desc in modules.items()) or "(none)"
    response = _create(
        _client(), "profile",
        model=READ_MODEL,
        **model_config.no_thinking(READ_MODEL),
        max_tokens=1500,
        system=("You classify a startup from its own data-room documents for a due diligence report. Base every "
                "field only on the documents given; do not guess from the company's name. `industry`: a short "
                "plain phrase for what the company sells and to whom. `business_model`: how it makes money. "
                "`stage`: e.g. pre-product, pre-revenue, early revenue, growth, mature. `regulated_by`: the "
                "kinds of regulator or rules that govern its products or operations (e.g. food safety, "
                "consumer product safety, financial regulator, health-product regulator, data privacy); [] if "
                "none stand out. `modules`: pick an optional module only when the documents clearly show its "
                "description fits this company's own product, and quote or cite the document that shows it in "
                "`evidence`; a passing mention, a competitor's product or an investor's other holdings is not "
                "enough. JSON only."),
        output_config=_output_config(_Profile, None, READ_MODEL),
        messages=[{"role": "user", "content": (
            f"Company: {company_name}.\n\nOptional modules (name: when it applies):\n{listing}\n\n"
            f"### The company's documents\n{context}")}],
    )
    return parse_structured_response(response, _Profile)


# ------------------------------------------------------ contradiction check --

class _Contradiction(__import__("pydantic").BaseModel):
    id: str
    issue: str
    correction: str


class _Contradictions(__import__("pydantic").BaseModel):
    contradictions: list[_Contradiction]


def check_contradictions(company_name: str, fact_store: str, sentences: list[tuple[str, str]]) -> list[dict]:
    """One reading-model call: which report sentences contradict the fact
    store (wrong figure, date, role, superseded version, filing status)?"""
    listing = "\n".join(f"[{sid}] {s}" for sid, s in sentences)
    response = _create(
        _client(), "verify_contradictions",
        model=READ_MODEL,
        **model_config.no_thinking(READ_MODEL),
        max_tokens=6000,
        system=("You check sentences from a due diligence report against an authoritative fact store. Report a "
                "sentence only if it clearly CONTRADICTS the fact store: a different figure, date or share count; "
                "a superseded version cited as current; a person's role stated wrongly (e.g. an advisory board "
                "member called a director); something called unfiled or unconfirmed that the store confirms. "
                "Omissions and sentences the store does not address are NOT contradictions. Respond with JSON only."),
        output_config=_output_config(_Contradictions, None, READ_MODEL),
        messages=[{"role": "user", "content": (
            f"Company: {company_name}.\n\n### Fact store\n{fact_store[:120_000]}\n\n### Report sentences\n{listing}\n\n"
            "Return each contradicting sentence's id, the issue, and the corrected statement.")}],
    )
    out = parse_structured_response(response, _Contradictions)
    return [c.model_dump() for c in out.contradictions]


# --------------------------------------------------------- absence check --

class _AbsenceVerdict(__import__("pydantic").BaseModel):
    id: str
    overturned: bool
    document: str
    correction: str


class _AbsenceVerdicts(__import__("pydantic").BaseModel):
    verdicts: list[_AbsenceVerdict]


class _Rewrite(__import__("pydantic").BaseModel):
    id: str
    text: str


class _Rewrites(__import__("pydantic").BaseModel):
    rewrites: list[_Rewrite]


def verify_absence_claims(company_name: str, items: list[tuple[str, str, list[str]]]) -> dict[str, dict]:
    """items: (claim id, claim sentence, candidate fact cards). One reading-
    model call: is each "missing / unsigned / unconfirmed" claim contradicted
    by a document that is in the data room?"""
    parts = []
    for cid, claim, cards in items:
        parts.append(f"=== Claim {cid} ===\n{claim}\n--- Candidate documents in the data room ---\n"
                     + "\n\n".join(cards))
    response = _create(
        _client(), "absence_check",
        model=READ_MODEL,
        **model_config.no_thinking(READ_MODEL),
        max_tokens=12000,
        system=("You check a due diligence report's claims that a document is missing, unsigned, undated, not "
                "countersigned, unfiled, unrecorded, undocumented, unconfirmed or only a form, against documents "
                "that ARE in the data room (fact card, signature status, family/version, and the matching page "
                "text). A claim is overturned only if a listed document clearly is the thing claimed missing, or "
                "shows it signed, dated, countersigned, filed, recorded or confirmed -- or a later response, "
                "counsel letter or official record settles it. If the claim cites a superseded draft while the "
                "current version is executed, it is overturned. Be strict: a merely related document does not "
                "overturn a claim. Respond with JSON only."),
        output_config=_output_config(_AbsenceVerdicts, None, READ_MODEL),
        messages=[{"role": "user", "content": (
            f"Company: {company_name}. For each claim return: id; overturned (true/false); document (the data-room "
            f"path that overturns it, or \"\"); correction (one sentence stating what that document actually "
            f"shows, with its date and signature status, or \"\").\n\n" + "\n\n".join(parts))}],
    )
    out = parse_structured_response(response, _AbsenceVerdicts)
    return {v.id: {"overturned": v.overturned, "document": v.document, "correction": v.correction}
            for v in out.verdicts}


def rewrite_absence_units(company_name: str, units: list[tuple[str, str, list[str], bool]],
                          context: str = "", purpose: str = "absence_rewrite") -> dict[str, str]:
    """units: (id, original text, corrections, is_table_row). One drafting-
    model call rewrites each passage so it states what the documents show,
    changing nothing else."""
    parts = []
    for uid, text, corrections, is_row in units:
        note = (" (a table row: keep exactly the same number of ' | '-separated cells)" if is_row else "")
        parts.append(f"=== {uid}{note} ===\nOriginal:\n{text}\nCorrections from the data room:\n"
                     + "\n".join(f"- {c}" for c in corrections))
    response = _create(
        _client(), purpose,
        model=DRAFTING_MODEL,
        **model_config.no_thinking(DRAFTING_MODEL),
        max_tokens=16000,
        system=("You correct passages of a due diligence report: a passage may wrongly say a document is "
                "missing, unsigned or unconfirmed, contradict the fact store, use forbidden wording, or need a "
                "missing fact added. Rewrite each passage so it applies every listed correction -- with exact "
                "figures, names, dates and signature status -- and keep everything else (style, other figures "
                "and statements, **bold** lead-ins) unchanged. Respond with JSON only."),
        output_config=_output_config(_Rewrites, None, DRAFTING_MODEL),
        messages=[{"role": "user", "content": f"Company: {company_name}.\n\n"
                   + (f"### Fact store (authoritative)\n{context}\n\n" if context else "")
                   + "\n\n".join(parts)}],
    )
    out = parse_structured_response(response, _Rewrites)
    return {r.id: r.text for r in out.rewrites}


# --------------------------------------------------------- gap/mitigation --

GAP_ANALYSIS_SYSTEM_PROMPT = """\
You are a venture investor's diligence lead identifying gaps and \
weaknesses in a due diligence report before it goes to the investment \
committee. Be specific and concrete -- name the actual missing document, \
unverified claim, or unresolved risk, not a generic category. Ground your \
analysis in what the report and QA review actually say, not general \
startup-investing commentary.

Respond with JSON only, matching the required schema exactly.
"""

MITIGATION_SYSTEM_PROMPT = """\
You are a venture investor's diligence lead proposing concrete mitigation \
steps for each gap identified in a prior gap analysis. For each gap, \
propose a specific, actionable step the company or the investor could take \
before or as a condition of closing -- not a vague recommendation to \
"gather more information."

Respond with JSON only, matching the required schema exactly. Your \
`gap_title` values must exactly match the gap titles you were given.
"""


def analyze_gaps(company_name: str, report_text: str, qa_summary_text: str) -> GapAnalysisOutput:
    prompt = (
        f"Based on the provided {company_name} due diligence report and QA review below, "
        f"what are the potential gaps or weaknesses that investors might perceive in this "
        f"investment?\n\n"
        f"### Compiled due diligence report\n{report_text}\n\n"
        f"### QA assessment scores and findings\n{qa_summary_text}"
    )
    response = _create(
        _client(), "gap_analysis",
        model=GAP_MITIGATION_MODEL,
        **model_config.no_thinking(GAP_MITIGATION_MODEL),
        max_tokens=32000,
        system=GAP_ANALYSIS_SYSTEM_PROMPT + "\n" + CALIBRATION_GUIDE,
        output_config=_output_config(GapAnalysisOutput, "medium", GAP_MITIGATION_MODEL),
        messages=[{"role": "user", "content": prompt}],
    )
    return parse_structured_response(response, GapAnalysisOutput)


def generate_mitigations(company_name: str, gap_analysis: GapAnalysisOutput) -> MitigationOutput:
    gaps_text = "\n\n".join(f"- **{g.title}** ({g.severity}): {g.description}" for g in gap_analysis.gaps)
    prompt = (
        f"Build a mitigation strategy for each weakness identified in the {company_name} "
        f"due diligence report's gap analysis below.\n\n### Gap analysis\n{gap_analysis.summary}\n\n{gaps_text}"
    )
    response = _create(
        _client(), "mitigation",
        model=GAP_MITIGATION_MODEL,
        **model_config.no_thinking(GAP_MITIGATION_MODEL),
        max_tokens=32000,
        system=MITIGATION_SYSTEM_PROMPT,
        output_config=_output_config(MitigationOutput, "medium", GAP_MITIGATION_MODEL),
        messages=[{"role": "user", "content": prompt}],
    )
    return parse_structured_response(response, MitigationOutput)
