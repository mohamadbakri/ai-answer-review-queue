# AI Answer Review Queue

When a document assistant gives the right number but cites the wrong policy, what should a reviewer do? This Python CLI turns failed cases from [RAG Answer Evals](https://github.com/mohamadbakri/rag-answer-evals) into a local review queue. Each item includes the question, predicted answer, cited page text, and expected evidence. A reviewer can correct an answer or dispute the benchmark label. SQLite keeps the original evidence alongside the decision.

## Try a review

Python 3.9+ is enough for the demo. Run these commands from the repository root. Each command uses the same local database.

    python review.py import --run demo
    python review.py metrics --run demo
    python review.py queue --run demo

The bundled report has 12 handwritten predictions against fictional policies. Five enter the queue: two unsupported answers, two citation errors, and one wrong answer. Open case T4 in the queue. Its prediction gives the correct 48-hour deadline but cites a laptop return policy. The rail refund policy appears on page 2 of the travel document.

Record a decision after reading both pages:

    python review.py decide T4 --run demo --reviewer Sam --outcome correct --note "The cited page covers laptops. Travel page 2 specifies the rail refund window." --replacement "48 hours [travel.pdf, page 2]"
    python review.py metrics --run demo
    python review.py export --run demo

The pending count falls from five to four. The export contains both the original citation and Sam's correction. If the expected label itself needs review, use the dispute outcome with a note and omit the replacement. Reviewer names are self-reported. This local tool assumes a trusted reviewer.

## Use with another evaluation

    python review.py import --run prompt-v2 --report path/to/report.json --labels path/to/cases.json --pages path/to/pages.json

Supply the JSON report, question labels, and source pages from the same evaluation. The files in [examples](examples) show the format and come from the companion evaluation repository. Re-importing identical inputs preserves decisions. Changed inputs require a new run name. To use a different database, pass the global option before the command, for example `python review.py --db trial.sqlite3 metrics --run demo`.

## Compare two real model runs

With [rag-answer-evals](https://github.com/mohamadbakri/rag-answer-evals) cloned alongside this repository, replay the local Llama 3.2 experiment:

    python review.py import --run base --report ../rag-answer-evals/results/baseline.json
    python review.py import --run examples --report ../rag-answer-evals/results/examples.json
    python review.py compare base examples

The worked-example prompt resolved eight previous failures and introduced zero new failures. T3, U2 and U3 still failed. Inspect U3 in the queue to see a rail policy used for a bus question. The comparison uses evaluation outcomes before any human correction. It checks that both imports used the same labels and pages. For older databases, import the original files again to record their benchmark fingerprints.

## What the metrics mean

| Metric | Interpretation |
| --- | --- |
| evaluated / flagged | Total cases imported and cases sent to a reviewer |
| pending / reviewed | Flagged cases awaiting a decision or already resolved |
| by_failure_reason | One primary reason per flagged case. Unsupported answers take precedence, then answer errors, then citation errors. |
| mean_review_seconds | Mean elapsed time from import until decision across resolved cases, including queue wait. Null until the first decision. |

The decisions table accepts one decision per case per run, even when two reviewers submit at the same time. The export is a record for investigation. Human decisions do not automatically change the assistant, the gold labels, or its published benchmark score.

## Run the checks

    python -m pip install -r requirements-dev.txt
    python -m pytest -q

The suite covers retrying an import after review, conflicting decisions, changed evidence, missing labels, and incomplete corrections. GitHub Actions runs it on push and pull request.
