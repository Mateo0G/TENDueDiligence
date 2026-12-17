"""Rosters merged in Python from every current fact card (P5): people,
agreements, performance metrics and IP events -- so each report gets the
full list it must cover (every consultant, fee, recovery figure,
recordation date), not whatever its retrieval happened to surface.

Also the employer vs competitor check, deterministic: every person's prior
employers against the competitor list (industry seeds + competitors named
in the research memo). Each overlap is a required, disclosed fact for the
Competition and HR reports (a draft once recommended "checking whether"
team members had worked at competitors when the documents already showed
most of the technical team had).
"""
import re

from app import evidence, industry_config, repo

_SUFFIX = re.compile(r",?\s+(inc|llc|l\.l\.c|corp|corporation|ltd|limited|gmbh|plc|co|company|lp)\.?$", re.I)


def norm_name(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", re.sub(r"\(.*?\)", "", str(s).lower())).strip()


def _org_tokens(name: str) -> set[str]:
    """Distinctive tokens of an organization name ("Acme Diagnostics
    (Parent Holdings)" -> {"acme", "parent", "holdings"}), generic words dropped."""
    generic = {"inc", "llc", "corp", "the", "of", "and", "diagnostics", "health", "healthcare", "sciences",
               "scientific", "laboratories", "labs", "international", "medical", "technologies", "group", "bio"}
    words = re.findall(r"[a-z0-9]{3,}", _SUFFIX.sub("", name.lower()))
    return {w for w in words if w not in generic}


def build(job_id) -> dict:
    files, _ = evidence.unique_files(job_id)
    people: dict[str, dict] = {}
    agreements, metrics, ip_events = {}, {}, {}
    for f in files:
        d = f.get("digest") or {}
        if d.get("superseded_by") or d.get("fallback"):
            continue
        src = f.get("source_path") or f["original_filename"]
        for p in d.get("people") or []:
            key = norm_name(p.get("name", ""))
            if len(key) < 4 or " " not in key:  # need a first and last name
                continue
            e = people.setdefault(key, {"name": p["name"], "roles": [], "prior_employers": [], "equity": [],
                                        "comp": [], "sources": []})
            for k_src, k_dst in (("role", "roles"), ("equity", "equity"), ("comp", "comp")):
                v = (p.get(k_src) or "").strip()
                if v and v not in e[k_dst]:
                    e[k_dst].append(v)
            for emp in p.get("prior_employers") or []:
                if emp and emp not in e["prior_employers"]:
                    e["prior_employers"].append(emp)
            if src not in e["sources"]:
                e["sources"].append(src)
        for a in d.get("agreements") or []:
            key = (norm_name(a.get("counterparty", "")), a.get("type", "").lower(), a.get("date", ""))
            if key[0] and key not in agreements:
                agreements[key] = {**a, "source": src}
        for m in d.get("performance_metrics") or []:
            key = (m.get("metric", "").lower(), m.get("value", ""), m.get("matrix", "").lower())
            if key[0] and key not in metrics:
                metrics[key] = {**m, "source": src}
        for ev in d.get("ip_events") or []:
            key = (re.sub(r"\W", "", ev.get("number", "")), ev.get("event", "").lower(), ev.get("date", ""))
            if key[0] and key not in ip_events:
                ip_events[key] = {**ev, "source": src}
    return {"people": sorted(people.values(), key=lambda p: (-len(p["sources"]), p["name"])),
            "agreements": sorted(agreements.values(), key=lambda a: (a.get("counterparty", ""), a.get("date", ""))),
            "performance_metrics": list(metrics.values()),
            "ip_events": sorted(ip_events.values(), key=lambda e: (e.get("number", ""), e.get("date", "")))}


# ------------------------------------------------- entity and role register --

GOVERNANCE = re.compile(r"\b(board (?:members?|seats?|observers?)|directors?|observers?|"
                        r"chair(?:man|woman|person)?s?|board of directors)\b", re.I)
_ENDED = re.compile(r"\b(former(?:ly)?|until|resigned|left|stepped down|ended|terminated|through)\b", re.I)
_ORG_WORD = re.compile(r"\b(inc|llc|l\.?p|fund|capital|partners|ventures|holdings|corp|corporation|ltd|trust|"
                       r"university|bank|foundation|group|company|associates|management)\b\.?", re.I)


def parse_signatory(text: str, parties: list[str]) -> tuple[str, str, str]:
    """("Jane Doe, Managing Partner, Acme Fund III, L.P.") -> (name, title,
    entity). The entity is a party of the document named in the line, else
    the first comma part that looks like an organization."""
    parts = [p.strip(" .;") for p in re.split(r",|\s+--?\s+|\s+for\s+|\s+on behalf of\s+|\(|\)", text or "")
             if p and p.strip(" .;")]
    if not parts:
        return "", "", ""
    name = parts[0]
    low = (text or "").lower()
    entity = next((p for p in sorted(parties or [], key=len, reverse=True)
                   if len(p) > 3 and norm_name(p) and norm_name(p) in norm_name(low) and norm_name(p) != norm_name(name)), "")
    if not entity:
        entity = next((p for p in parts[1:] if _ORG_WORD.search(p)), "")
    title = next((p for p in parts[1:] if p != entity and not _ORG_WORD.search(p)), "")
    return name, title, entity


def build_register(job_id) -> dict:
    """People with dated role histories and the entities they sign for;
    organizations with governance rights and signatories."""
    from app import doc_registry

    files, _ = evidence.unique_files(job_id)
    people: dict[str, dict] = {}
    orgs: dict[str, dict] = {}
    job = repo.get_job(job_id) or {}
    kf = job.get("key_facts") or {}
    own = set().union(*[_org_tokens(n) for n in (job.get("company_name"), kf.get("legal_name"), kf.get("short_name"))
                        if n]) if job else set()

    def person(name: str) -> dict:
        return people.setdefault(norm_name(name), {"name": name, "roles": [], "signs_for": []})

    def org(name: str) -> dict:
        return orgs.setdefault(norm_name(_SUFFIX.sub("", name)), {"name": name, "governance_rights": [],
                                                                  "signatories": []})

    for f in files:
        d = f.get("digest") or {}
        if d.get("superseded_by") or d.get("fallback"):
            continue
        src = f.get("source_path") or f["original_filename"]
        date = doc_registry.parse_date(d.get("document_date"))
        for p in d.get("people") or []:
            key = norm_name(p.get("name", ""))
            role = (p.get("role") or "").strip()
            if len(key) < 4 or " " not in key or not role:
                continue
            e = person(p["name"])
            if not any(r["role"] == role for r in e["roles"]):
                e["roles"].append({"role": role, "date": date, "source": src, "ended": bool(_ENDED.search(role))})
        for sig in d.get("signatories") or []:
            name, title, entity = parse_signatory(sig, d.get("parties") or [])
            if not entity or len(norm_name(name)) < 4 or " " not in norm_name(name) or _ORG_WORD.search(name):
                continue
            e = person(name)
            if not any(x["entity"] == entity and x["source"] == src for x in e["signs_for"]):
                e["signs_for"].append({"entity": entity, "title": title, "source": src, "date": date,
                                       "own": bool(own and _org_tokens(entity) & own)})
            o = org(entity)
            if name not in o["signatories"]:
                o["signatories"].append(name)
        for x in d.get("ledger_facts") or []:
            attr = (x.get("attribute") or "").lower()
            subj = x.get("subject") or ""
            if subj and re.search(r"board|observer|director|designat|governance|voting", attr) and _ORG_WORD.search(subj):
                o = org(subj)
                right = f"{x.get('attribute')}: {x.get('value')}"
                if not any(r["right"] == right for r in o["governance_rights"]):
                    o["governance_rights"].append({"right": right, "source": src, "date": date})
    for e in people.values():
        e["roles"].sort(key=lambda r: r["date"] or "", reverse=True)
        e["governance"] = any(GOVERNANCE.search(r["role"]) for r in e["roles"])
    return {"people": sorted(people.values(), key=lambda p: p["name"]),
            "orgs": sorted(orgs.values(), key=lambda o: o["name"])}


def render_register(reg: dict | None, max_people: int = 60) -> str:
    if not reg or not (reg.get("people") or reg.get("orgs")):
        return ""
    lines = ["### Entity and role register",
             "Roles as the documents state them, latest first. Signing a document for an entity is NOT a board, "
             "observer or officer role of the company; an entity's governance right (e.g. to designate a "
             "director) is not a seat held by the person who signs for it."]
    # The people where roles matter most: governance roles, outside signers,
    # then those with dated or ended roles.
    people = sorted(reg.get("people", []), key=lambda p: (
        not p.get("governance"), not any(not s.get("own") for s in p["signs_for"]),
        not any(r["ended"] for r in p["roles"]), p["name"]))
    n = 0
    for p in people:
        if n >= max_people:
            break
        roles = "; ".join(f"{r['role'][:90]}" + (f" ({r['date']})" if r["date"] else "") for r in p["roles"][:2])
        signs = "; ".join(f"{s['entity']}" + (f" as {s['title']}" if s["title"] else "") for s in p["signs_for"][:2])
        if not roles and not signs:
            continue
        n += 1
        lines.append(f"- {p['name']}: {roles or 'no role stated'}" + (f" | signs for: {signs}" if signs else ""))
    for o in reg.get("orgs", []):
        if o["governance_rights"]:
            lines.append(f"- {o['name']} (entity): " + "; ".join(f"{r['right'][:160]}" for r in o["governance_rights"][:2])
                         + (f" | its signatories: {', '.join(o['signatories'][:4])}" if o["signatories"] else ""))
    return "\n".join(lines)


_DESCRIPTIVE = re.compile(r"\b(of|for|the|and|spouse|estate|trust|trustee|unknown|investor|holder)\b", re.I)
_PARTICLE = {"de", "da", "van", "von", "der", "del", "la", "le", "di", "du"}


def _personal_name(name: str) -> bool:
    """A real person's name, not a description such as "Spouse of X" or
    "Investor (unnamed)": 2-4 words, each capitalised (particles excepted)."""
    words = re.findall(r"[^\s]+", (name or "").strip())
    if not 2 <= len(words) <= 4 or _DESCRIPTIVE.search(name) or re.search(r"[()\d]", name):
        return False
    return all(w[0].isupper() or w.lower() in _PARTICLE for w in words)


def role_conflicts(sentences: list[tuple[str, str]], reg: dict | None) -> list[dict]:
    """Sentences that put a board/observer/director word next to a person
    whom the documents show only signing for an entity, never in a
    governance role. sentences: (id, text). Deterministic; each hit becomes
    a conditional fix for the rewrite call.

    A person is found by full name, or by surname only when no other
    register person shares it; the governance word must sit in the same
    clause (within 60 characters, no sentence or semicolon break)."""
    if not reg:
        return []
    people = [p for p in reg.get("people", []) if _personal_name(p.get("name", ""))]
    surnames: dict[str, int] = {}
    for p in people:
        last = p["name"].split()[-1].lower()
        surnames[last] = surnames.get(last, 0) + 1
    # Only people who sign for OUTSIDE entities (investors, counterparties):
    # the company's own officers may hold board seats the cards don't state.
    signers = [p for p in people if not p.get("governance")
               and any(not s.get("own") for s in p["signs_for"])
               and not any(s.get("own") for s in p["signs_for"])]
    out = []
    for sid, text in sentences:
        for p in signers:
            last = p["name"].split()[-1]
            pats = [re.escape(p["name"])]
            if surnames.get(last.lower(), 0) == 1:
                pats.append(rf"\b{re.escape(last)}\b")
            hit = None
            for m in re.finditer("|".join(pats), text):
                lo, hi = max(0, m.start() - 60), m.end() + 60
                window = text[lo:hi]
                # Stay inside the clause that names the person.
                left = re.split(r"[.;]\s", text[lo:m.start()])[-1]
                right = re.split(r"[.;]\s", text[m.end():hi])[0]
                g = GOVERNANCE.search(left + text[m.start():m.end()] + right)
                if g and window:
                    hit = g
                    break
            if hit:
                s = next(x for x in p["signs_for"] if not x.get("own"))
                out.append({"id": sid, "person": p["name"], "word": hit.group(0),
                            "fix": f"If this sentence gives {p['name']} a {hit.group(0)} role, correct it: the "
                                   f"documents show {p['name']} signing for {s['entity']} ({s['source']}) and "
                                   f"give no board, observer or director role; name the person the documents "
                                   f"do give that role, or drop the name."})
                break
    return out


def competitor_names(context_text: str, research_memo: str) -> list[str]:
    names = []
    for ind in industry_config.detect(context_text):
        names += ind.get("competitors") or []
    # Competitor headings / table rows in the research memo ("### 3. Acme Corp", "| Acme Corp |").
    for m in re.finditer(r"(?m)^#+\s*(?:\d+[.)]\s*)?([A-Z][\w&.\- ]{2,40})", research_memo or ""):
        names.append(m.group(1).strip())
    return list(dict.fromkeys(names))


def employer_overlaps(people: list[dict], competitors: list[str]) -> list[dict]:
    comp_tokens = [(c, _org_tokens(c)) for c in competitors]
    out, seen = [], set()
    for p in people:
        for emp in p["prior_employers"]:
            et = _org_tokens(emp)
            for comp, ct in comp_tokens:
                if ct and et & ct and (p["name"], comp) not in seen:
                    seen.add((p["name"], comp))
                    out.append({"person": p["name"], "employer": emp, "competitor": comp})
                    break
    return out


def render(rosters: dict | None, report: str) -> str:
    """The roster a report must cover, as compact rows."""
    if not rosters:
        return ""
    if report in ("hr",):
        rows = [f"- {p['name']} | {'; '.join(p['roles'])[:200]} | prior: {', '.join(p['prior_employers'])[:160] or '-'}"
                f" | equity: {'; '.join(p['equity'])[:160] or '-'} | comp: {'; '.join(p['comp'])[:120] or '-'}"
                for p in rosters.get("people", [])[:80]]
        title = "People roster (name | role | prior employers | equity | compensation)"
    elif report in ("contracts",):
        rows = [f"- {a.get('counterparty')} | {a.get('type')} | {a.get('date')} | fee: {a.get('fee') or '-'} | "
                f"executed: {a.get('executed')}" for a in rosters.get("agreements", [])[:120]]
        title = "Agreements roster (counterparty | type | date | fee | executed)"
    elif report in ("scitech",):
        rows = [f"- {m.get('metric')}: {m.get('value')} | matrix: {m.get('matrix') or '-'} | n: {m.get('n') or '-'} "
                f"({m.get('source')})" for m in rosters.get("performance_metrics", [])[:80]]
        title = "Performance metrics roster (metric | value | matrix | n)"
    elif report in ("ip",):
        rows = [f"- {e.get('number')} | {e.get('event')} | {e.get('date')} | reel/frame: {e.get('reel_frame') or '-'}"
                for e in rosters.get("ip_events", [])[:80]]
        title = "IP events roster (number | event | date | reel/frame)"
    else:
        rows, title = [], ""
    overlaps = rosters.get("employer_overlaps") or []
    extra = ""
    if overlaps and report in ("hr", "competition", "competition_supp", "executive_summary"):
        extra = ("\nRequired disclosure -- team members who previously worked at a competitor (state each as a "
                 "fact, do not recommend checking it):\n"
                 + "\n".join(f"- {o['person']}: formerly at {o['employer']} (competitor: {o['competitor']})"
                             for o in overlaps))
    if not rows and not extra:
        return ""
    body = (f"### {title} -- cover every row, in a table or in prose\n" + "\n".join(rows)) if rows else ""
    return (body + extra).strip()


def compute_and_store(job_id) -> dict:
    job = repo.get_job(job_id)
    r = build(job_id)
    research = (job.get("research") or {}).get("memo", "")
    r["employer_overlaps"] = employer_overlaps(r["people"], competitor_names(
        evidence.research_context(job_id), research))
    r["register"] = build_register(job_id)
    repo.set_job_rosters(job_id, r)
    return {k: len(v) for k, v in r.items()}
