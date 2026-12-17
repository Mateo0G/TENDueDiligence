from app import pipeline


def test_test_label_only_after_the_company_name(monkeypatch):
    monkeypatch.setattr(pipeline, "company_names", lambda job_id, label: ("Acme Robotics, Inc.", "Acme Robotics"))
    assert pipeline.leaked_names("j", "Acme Robotics", ["Cassette (test) price: $60 per test"]) == []
    assert pipeline.leaked_names("j", "Acme Robotics", ["Acme Robotics (test) builds arms"]) == ["Acme Robotics (test)"]
    assert pipeline.leaked_names("j", "Acme Robotics (test)", ["About Acme Robotics (Test)."]) == ["Acme Robotics (Test)"]
    assert pipeline.leaked_names("j", "Acme Robotics", ["ZZ draft"]) == ["ZZ"]
