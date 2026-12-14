"""Local human review queue for RAG Answer Evals reports (Python 3.9+)."""
import argparse
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

EXAMPLES = Path(__file__).resolve().parent / "examples"


def connect(path):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS runs (
            name TEXT PRIMARY KEY, digest TEXT NOT NULL, total INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS benchmarks (
            run TEXT PRIMARY KEY REFERENCES runs(name), fingerprint TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS cases (
            run TEXT NOT NULL REFERENCES runs(name), case_id TEXT NOT NULL,
            reason TEXT NOT NULL, context TEXT NOT NULL,
            queued_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (run, case_id)
        );
        CREATE TABLE IF NOT EXISTS decisions (
            run TEXT NOT NULL, case_id TEXT NOT NULL, reviewer TEXT NOT NULL,
            outcome TEXT NOT NULL CHECK (outcome IN ('correct', 'dispute')),
            note TEXT NOT NULL, replacement TEXT,
            decided_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (run, case_id),
            FOREIGN KEY (run, case_id) REFERENCES cases(run, case_id)
        );
    """)
    return db


def page_text(pages, name, page):
    source = pages.get(name, [])
    if isinstance(page, int) and 1 <= page <= len(source):
        return source[page - 1]
    return None


def review_context(row, label, pages):
    pred = row["prediction"]
    return {
        "question": label["question"], "model_answer": pred["answer"],
        "cited_evidence": [
            {**c, "text": page_text(pages, c["document"], c["page"])}
            for c in pred["citations"]
        ],
        "expected_answer": label["answer"], "expected_document": label["document"],
        "expected_page": label["page"],
        "expected_evidence": page_text(pages, label["document"], label["page"]),
    }


def import_run(db, name, report, labels, pages):
    cases = report["cases"]
    label_by_id = {label["id"]: label for label in labels}
    ids = {case["id"] for case in cases}
    if len(ids) != len(cases) or len(labels) != len(label_by_id) or ids != set(label_by_id):
        raise ValueError("Case IDs must be unique and match across report and labels.")
    digest = hashlib.sha256(json.dumps([report, labels, pages], sort_keys=True).encode()).hexdigest()
    pending = []
    for case in cases:
        flags = [case[k] for k in ("answerable", "answer_ok", "sources_ok", "passed")]
        if any(type(flag) is not bool for flag in flags):
            raise ValueError("Evaluation flags must be booleans.")
        known, answer_ok, sources_ok, passed = flags
        label = label_by_id[case["id"]]
        if (passed != (answer_ok and sources_ok) or known != (label["answer"] is not None)
                or case["expected"] != label["answer"]):
            raise ValueError("Report flags or expected answers conflict with labels.")
        if known and page_text(pages, label["document"], label["page"]) is None:
            raise ValueError("A labeled evidence page is missing.")
        if not passed:
            reason = "abstention" if not known else "answer" if not answer_ok else "citation"
            context = review_context(case, label, pages)
            pending.append((name, case["id"], reason, json.dumps(context)))

    with db:
        added = db.execute("INSERT INTO runs VALUES (?, ?, ?) ON CONFLICT(name) DO NOTHING",
                           (name, digest, len(cases))).rowcount
        if not added:
            if db.execute("SELECT digest FROM runs WHERE name=?", (name,)).fetchone()[0] != digest:
                raise ValueError("That run name already identifies different inputs. Choose a new name.")
        fingerprint = hashlib.sha256(json.dumps([labels, pages], sort_keys=True).encode()).hexdigest()
        db.execute("INSERT OR IGNORE INTO benchmarks VALUES (?, ?)", (name, fingerprint))
        if not added:
            return {"run": name, "new_cases": 0, "already_imported": True}
        db.executemany("INSERT INTO cases(run, case_id, reason, context) VALUES (?, ?, ?, ?)", pending)
    return {"run": name, "new_cases": len(pending), "already_imported": False}


def decide(db, run, case_id, reviewer, outcome, note, replacement=None):
    if not reviewer.strip() or not note.strip():
        raise ValueError("Reviewer and decision note must contain text.")
    if outcome == "correct" and not (replacement or "").strip():
        raise ValueError("A correction needs the complete replacement answer, including its source if applicable.")
    if outcome == "dispute" and replacement:
        raise ValueError("Record the labeling concern in the note for a disputed case.")
    with db:
        if not db.execute("SELECT 1 FROM cases WHERE run=? AND case_id=?", (run, case_id)).fetchone():
            raise ValueError("No flagged case matches that run and case ID.")
        inserted = db.execute("""
            INSERT INTO decisions(run, case_id, reviewer, outcome, note, replacement)
            VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(run, case_id) DO NOTHING
        """, (run, case_id, reviewer.strip(), outcome, note.strip(), replacement)).rowcount
        if not inserted:
            raise ValueError("Another decision is already recorded for this case.")
    return {"run": run, "case_id": case_id, "outcome": outcome}


def require_run(db, run):
    row = db.execute("SELECT total FROM runs WHERE name=?", (run,)).fetchone()
    if row is None:
        raise ValueError("Unknown run. Import the evaluation report first.")
    return row["total"]


def status(db, run):
    total = require_run(db, run)
    summary = dict(db.execute("""
        SELECT count(*) AS flagged, count(d.case_id) AS reviewed,
               count(*) - count(d.case_id) AS pending,
               round(avg(strftime('%s', d.decided_at) - strftime('%s', c.queued_at)), 1) AS mean_review_seconds
        FROM cases c LEFT JOIN decisions d USING (run, case_id) WHERE c.run=?
    """, (run,)).fetchone())
    reasons = dict(db.execute("SELECT reason, count(*) FROM cases WHERE run=? GROUP BY reason", (run,)))
    return {"run": run, "evaluated": total, **summary, "by_failure_reason": reasons}


def records(db, run, pending_only):
    require_run(db, run)
    rows = db.execute("""
        SELECT c.*, d.reviewer, d.outcome, d.note, d.replacement, d.decided_at
        FROM cases c LEFT JOIN decisions d USING (run, case_id)
        WHERE c.run=? AND (?=0 OR d.case_id IS NULL)
        ORDER BY CASE c.reason WHEN 'abstention' THEN 0 WHEN 'citation' THEN 1 ELSE 2 END, c.case_id
    """, (run, int(pending_only)))
    result = []
    for row in rows:
        item = dict(row)
        item["context"] = json.loads(item["context"])
        result.append(item)
    return result


def compare(db, baseline, candidate):
    """Track changed failure IDs for runs evaluated on identical labeled questions."""
    for name in (baseline, candidate):
        require_run(db, name)
    fingerprints = dict(db.execute("SELECT run, fingerprint FROM benchmarks WHERE run IN (?, ?)",
                                   (baseline, candidate)))
    if baseline not in fingerprints or candidate not in fingerprints:
        raise ValueError("Re-import both original reports to register their benchmark fingerprints.")
    if fingerprints[baseline] != fingerprints[candidate]:
        raise ValueError("Compare runs with the same labels and source pages.")
    changes = {"resolved": [], "new_failures": [], "persistent": []}
    for row in db.execute("""
        SELECT case_id, max(run = ?) AS old_failure, max(run = ?) AS new_failure
        FROM cases WHERE run IN (?, ?) GROUP BY case_id ORDER BY case_id
    """, (baseline, candidate, baseline, candidate)):
        if row["old_failure"] and row["new_failure"]:
            category = "persistent"
        else:
            category = "resolved" if row["old_failure"] else "new_failures"
        changes[category].append(row["case_id"])
    return changes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="reviews.sqlite3")
    subs = parser.add_subparsers(dest="command", required=True)
    ingest = subs.add_parser("import", help="Queue failed cases from an evaluation report.")
    for key, name in [("report", "demo-report"), ("labels", "cases"), ("pages", "pages")]:
        ingest.add_argument("--" + key, type=Path, default=EXAMPLES / (name + ".json"))
    decision = subs.add_parser("decide", help="Record a correction or dispute a label.")
    decision.add_argument("case_id")
    decision.add_argument("--reviewer", required=True)
    decision.add_argument("--outcome", choices=["correct", "dispute"], required=True)
    decision.add_argument("--note", required=True)
    decision.add_argument("--replacement")
    for cmd in ["queue", "metrics", "export"]:
        subs.add_parser(cmd)
    for cmd in subs.choices.values():
        cmd.add_argument("--run", required=True)
    comparison = subs.add_parser("compare", help="Compare failure IDs for the same benchmark.")
    comparison.add_argument("baseline")
    comparison.add_argument("candidate")
    args = parser.parse_args()
    with closing(connect(args.db)) as db:
        if args.command == "import":
            inputs = [json.loads(path.read_text(encoding="utf-8"))
                      for path in (args.report, args.labels, args.pages)]
            result = import_run(db, args.run, *inputs)
        elif args.command == "decide":
            result = decide(db, args.run, args.case_id, args.reviewer, args.outcome,
                            args.note, args.replacement)
        elif args.command == "compare":
            result = compare(db, args.baseline, args.candidate)
        elif args.command == "metrics":
            result = status(db, args.run)
        else:
            result = records(db, args.run, pending_only=args.command == "queue")
    print(json.dumps(result, indent=2, ensure_ascii=True))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, sqlite3.Error, OSError) as error:
        sys.exit(str(error))
