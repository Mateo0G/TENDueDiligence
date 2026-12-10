"""The judge: one Claude call per evaluation section, at temperature 0,
returning a strict-JSON verdict per finding.

Transport: the Anthropic SDK directly when ANTHROPIC_API_KEY is set;
otherwise the staging app's token-protected proxy (JUDGE_URL + EVAL_TOKEN,
POST /eval/judge), which forwards one call and stores nothing.
"""
import json
import os
import urllib.error
import urllib.request

JUDGE_MODEL = os.environ.get("JUDGE_MODEL", "claude-sonnet-5")
MAX_TOKENS = 8000
SCORES = {"full": 1.0, "partial": 0.5, "missing": 0.0, "contradicts": 0.0}

SYSTEM = """\
You score a generated venture due diligence report against key findings \
from an approved reference report on the same company. You see the \
generated report's text for one evaluation section, its Executive Summary \
paragraph for that section, and passages elsewhere in the report that \
mention the findings' key values or names. Judge ONLY from that text.

For each finding return exactly one verdict:
- "full": the finding's substance is stated and every critical key value is \
present (format and rounding differences are fine: "$256.5K" = "about \
$256,500"; "Oct. 27, 2026" = "October 27, 2026"), and the framing does not \
oppose the expected stance.
- "partial": the right topic, but an older or different figure, some \
critical key values or detail missing, or a conclusion/framing different \
from the expected stance.
- "missing": the report does not address the finding.
- "contradicts": the report states something listed under must_not_say, or \
states a value or status that conflicts with the finding (a different price, \
"unsigned" where the finding says executed, a different person in a role). \
A conflicting statement anywhere in the provided text makes the verdict \
"contradicts", even if another passage states the finding correctly.

Critical key values are the figures, dates, identifiers and names. Key \
values that are phrases about framing ("expected at this stage") are judged \
as framing, not as required wording. Never reward wording similarity: \
score facts and framing only. The "located" hints come from Python string \
matching over the provided text; use them as pointers and check the context \
yourself (a located figure can be attached to the wrong thing).

evidence_quote: a verbatim quote of at most 40 words from the provided \
report text that supports the verdict ("" for missing). For "contradicts", \
quote the conflicting statement. reason: one sentence. Be consistent: the \
same text must always get the same verdict."""

SCHEMA = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "verdict": {"type": "string", "enum": ["full", "partial", "missing", "contradicts"]},
                    "evidence_quote": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["id", "verdict", "evidence_quote", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["results"],
    "additionalProperties": False,
}


def _params(user: str, temperature: bool = True) -> dict:
    p = {
        "model": JUDGE_MODEL,
        "max_tokens": MAX_TOKENS,
        "system": SYSTEM,
        "messages": [{"role": "user", "content": user}],
        "output_config": {"format": {"type": "json_schema", "schema": SCHEMA}},
        "thinking": {"type": "disabled"},
    }
    if temperature:
        p["temperature"] = 0
    return p


def _call_sdk(user: str) -> tuple[str, dict]:
    import anthropic

    client = anthropic.Anthropic()
    try:
        params = _params(user)
        with client.messages.stream(**params) as s:
            msg = s.get_final_message()
    except anthropic.BadRequestError as e:
        if "temperature" not in str(e).lower():
            raise
        with client.messages.stream(**_params(user, temperature=False)) as s:
            msg = s.get_final_message()
    if msg.stop_reason == "max_tokens":
        raise RuntimeError("judge output cut off at max_tokens")
    text = [b.text for b in msg.content if b.type == "text"][-1]
    u = msg.usage
    return text, {"input_tokens": u.input_tokens, "output_tokens": u.output_tokens}


def _call_proxy(user: str) -> tuple[str, dict]:
    url = os.environ["JUDGE_URL"].rstrip("/") + "/eval/judge"
    body = json.dumps(_params(user)).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "X-Eval-Token": os.environ["EVAL_TOKEN"]})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            out = json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"judge proxy HTTP {e.code}: {e.read().decode(errors='replace')[:500]}")
    return out["text"], out["usage"]


def call(user: str) -> tuple[list[dict], dict]:
    """(verdicts with numeric score, usage) for one section's prompt."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        text, usage = _call_sdk(user)
    elif os.environ.get("JUDGE_URL") and os.environ.get("EVAL_TOKEN"):
        text, usage = _call_proxy(user)
    else:
        raise SystemExit("No judge transport: set ANTHROPIC_API_KEY, or JUDGE_URL and EVAL_TOKEN for the staging proxy.")
    results = json.loads(text)["results"]
    for r in results:
        r["score"] = SCORES[r["verdict"]]
    return results, usage


def cost_usd(usage: dict) -> float:
    from app import model_config  # pricing table only; eval may read app code, never the reverse
    pin, pout = model_config.price(JUDGE_MODEL, usage.get("input_tokens", 0))[:2]
    return usage.get("input_tokens", 0) * pin / 1e6 + usage.get("output_tokens", 0) * pout / 1e6
