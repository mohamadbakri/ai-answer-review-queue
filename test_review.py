import json

import pytest

import review


@pytest.fixture
def inputs():
    return [json.loads((review.EXAMPLES / name).read_text(encoding="utf-8"))
            for name in ("demo-report.json", "cases.json", "pages.json")]


@pytest.fixture
def db(tmp_path):
    conn = review.connect(tmp_path / "review.sqlite3")
    yield conn
    conn.close()


def test_import_preserves_decisions_on_retry(db, inputs):
    assert review.import_run(db, "baseline", *inputs)["new_cases"] == 5
    review.decide(db, "baseline", "T4", "Sam", "correct", "Rail policy is on page 2.",
                  "48 hours [travel.pdf, page 2]")
    assert review.import_run(db, "baseline", *inputs)["already_imported"]
    metrics = review.status(db, "baseline")
    assert (metrics["evaluated"], metrics["pending"], metrics["reviewed"]) == (12, 4, 1)
    assert metrics["by_failure_reason"] == {"answer": 1, "citation": 2, "abstention": 2}
    exported = next(r for r in review.records(db, "baseline", False) if r["case_id"] == "T4")
    assert exported["context"]["cited_evidence"][0]["document"] == "learning.pdf"
    assert exported["context"]["expected_document"] == "travel.pdf"
    assert exported["replacement"].startswith("48 hours")
    assert "T4" not in [r["case_id"] for r in review.records(db, "baseline", True)]


def test_second_reviewer_cannot_replace_first_decision(db, inputs):
    review.import_run(db, "baseline", *inputs)
    review.decide(db, "baseline", "U2", "Sam", "dispute", "Recheck scope of question.")
    with pytest.raises(ValueError, match="already recorded"):
        review.decide(db, "baseline", "U2", "Lee", "correct", "Needs abstention", "UNKNOWN")
    assert review.status(db, "baseline")["reviewed"] == 1


def test_reused_run_name_rejects_changed_evidence(db, inputs):
    review.import_run(db, "baseline", *inputs)
    inputs[2]["travel.pdf"][1] = "A revised rail policy."
    with pytest.raises(ValueError, match="different inputs"):
        review.import_run(db, "baseline", *inputs)
    assert review.status(db, "baseline")["pending"] == 5


def test_missing_label_aborts_import(db, inputs):
    inputs[1].pop()
    with pytest.raises(ValueError, match="Case IDs"):
        review.import_run(db, "broken", *inputs)
    with pytest.raises(ValueError, match="Unknown run"):
        review.status(db, "broken")


def test_correction_requires_replacement(db, inputs):
    review.import_run(db, "baseline", *inputs)
    with pytest.raises(ValueError, match="replacement"):
        review.decide(db, "baseline", "T4", "Sam", "correct", "Wrong page.")
    assert review.status(db, "baseline")["pending"] == 5


def test_change_tracking_and_corpus_mismatch(db, inputs):
    review.import_run(db, "first", *inputs)
    row = next(row for row in inputs[0]["cases"] if row["id"] == "T4")
    row.update(sources_ok=True, passed=True)
    row["prediction"]["citations"][0]["document"] = "travel.pdf"
    review.import_run(db, "second", *inputs)
    assert review.compare(db, "first", "second")["resolved"] == ["T4"]
    assert review.compare(db, "second", "first")["new_failures"] == ["T4"]
    inputs[2]["travel.pdf"][0] = "New policy version"
    review.import_run(db, "other", *inputs)
    with pytest.raises(ValueError, match="same labels"):
        review.compare(db, "first", "other")
