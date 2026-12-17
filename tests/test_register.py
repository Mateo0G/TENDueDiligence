"""Entity and role register (2.4). Synthetic data only."""
from app import evidence, rosters


def _f(i, path, date, people=(), signatories=(), parties=(), ledger=()):
    return {"id": i, "original_filename": path, "source_path": path, "digest": {
        "document_date": date, "people": list(people), "signatories": list(signatories),
        "parties": list(parties), "ledger_facts": list(ledger)}}


def test_parse_signatory():
    assert rosters.parse_signatory("Jane Roe, Managing Partner, Acme Fund III, L.P.", ["Acme Fund III, L.P."]) == \
        ("Jane Roe", "Managing Partner", "Acme Fund III, L.P.")
    name, title, entity = rosters.parse_signatory("John Poe, CEO", [])
    assert name == "John Poe" and entity == ""


def _register(monkeypatch):
    files = [
        _f(1, "ira.pdf", "June 1, 2030", signatories=["Jane Roe, Managing Partner, Acme Fund III, L.P."],
           parties=["Acme Fund III, L.P.", "Widget Co"],
           ledger=[{"subject": "Acme Fund III, L.P.", "attribute": "board designation right",
                    "value": "may designate one director once it holds 10%", "as_of": "", "quote": ""}]),
        _f(2, "minutes_2029.pdf", "May 1, 2029", people=[{"name": "Ann Lee", "role": "advisory board member"}]),
        _f(3, "minutes_2030.pdf", "May 1, 2030",
           people=[{"name": "Ann Lee", "role": "former advisory board member, resigned April 2030"},
                   {"name": "Bo Chan", "role": "board observer"}]),
    ]
    files.append(_f(4, "consent.pdf", "June 2, 2030", signatories=["John Poe, CEO, Widget Co"],
                    parties=["Widget Co"]))
    monkeypatch.setattr(evidence, "unique_files", lambda job_id: (files, 0))
    monkeypatch.setattr(rosters.repo, "get_job", lambda job_id: {"company_name": "Widget Co", "key_facts": {}})
    return rosters.build_register("job")


def test_register_roles_dated_and_signers_separate(monkeypatch):
    reg = _register(monkeypatch)
    people = {p["name"]: p for p in reg["people"]}
    assert people["Ann Lee"]["roles"][0]["role"].startswith("former") and people["Ann Lee"]["roles"][0]["ended"]
    assert people["Jane Roe"]["signs_for"][0]["entity"] == "Acme Fund III, L.P."
    assert not people["Jane Roe"]["governance"] and people["Bo Chan"]["governance"]
    org = next(o for o in reg["orgs"] if o["name"].startswith("Acme Fund"))
    assert org["governance_rights"] and org["signatories"] == ["Jane Roe"]
    text = rosters.render_register(reg)
    assert "signs for: Acme Fund III, L.P. as Managing Partner" in text
    assert "board designation right" in text


def test_role_conflicts_flags_signer_called_observer(monkeypatch):
    reg = _register(monkeypatch)
    hits = rosters.role_conflicts([
        ("s1", "Bo Chan and Jane Roe (Acme Fund III) serve as board observers."),
        ("s2", "Jane Roe signed the IRA for Acme Fund III."),
        ("s3", "Bo Chan attends as a board observer."),
        ("s4", "The board is John Poe and two independent directors."),
    ], reg)
    assert [h["id"] for h in hits] == ["s1"] and hits[0]["person"] == "Jane Roe"


def _signer(name, entity="Outside Fund LP"):
    return {"name": name, "governance": [], "roles": [],
            "signs_for": [{"entity": entity, "own": False, "source": "side_letter.pdf"}]}


def test_role_conflicts_ignores_descriptive_names_and_shared_surnames():
    reg = {"people": [
        _signer("Spouse of Ann Vale"),            # a description, not a person
        {"name": "Ann Vale", "governance": ["director"], "roles": [], "signs_for": []},
        _signer("Lee Park"), _signer("Kim Park"),  # shared surname: full names only
    ]}
    hits = rosters.role_conflicts([
        ("s1", "Ann Vale is the CEO and a director."),
        ("s2", "The board comprises Vale and two independent directors."),
        ("s3", "Park serves as a board observer."),
        ("s4", "Kim Park serves as a board observer."),
    ], reg)
    assert [h["id"] for h in hits] == ["s4"]


def test_role_conflicts_needs_governance_word_in_the_same_clause():
    reg = {"people": [_signer("Raj Menon")]}
    hits = rosters.role_conflicts([
        ("s1", "Raj Menon received 20,000 options in 2022; separately, grants were made to new directors."),
        ("s3", "Raj Menon attends meetings as an observer."),
    ], reg)
    assert [h["id"] for h in hits] == ["s3"]
