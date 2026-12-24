# Signoff

An agent harness for [Physical-Engineering's Last Exam](https://github.com/google-research/ple) that works like a
design office: **no work leaves without a sign-off.**

A language model does the engineering. The harness does what a good office does around an engineer: it indexes the
project documents, keeps a register of requirements, has a second engineer check the result, and refuses to call a job
finished while a promised file is missing.

```
brief ─► intake ─► make ─► gate ─► independent check ─► fix ─► gate ─► closing summary
         no model   model   no model   model, fresh eyes   model   no model
```

| Step | What it does | Where |
|---|---|---|
| Intake | Reads every project file, notes superseded, draft and hidden content, builds a search index. No tokens. | `signoff/dataroom.py` |
| Make | One engineer with a shell, document search, drawing viewer and the requirements register. | `signoff/agent.py`, `signoff/prompts.py` |
| Register | One row per requirement: document, clause, value, evidence. Each citation is looked up in the document. No tokens. | `signoff/ledger.py` |
| Gate | Opens every promised file. Missing, broken, untouched or half-filled files go back to the engineer. No tokens. | `signoff/gate.py` |
| Check | A second engineer with a fresh context recomputes key numbers and hunts for one broken hard requirement. | `signoff/office.py` |
| Close | Restores the last good files if a late edit broke them, then writes the summary for the client. | `signoff/office.py` |

The office, not the model, decides when a task ends. A model that stops early is sent back. A model that fails is
replaced by a new one that starts from the register and the files on disk.

## Check it without spending anything

```bash
uv run --no-project --python 3.12 --with-requirements requirements.txt --with pytest pytest -q tests
```

The tests use a scripted model and an invented project. They replay early stops, dropped connections, rate limits, a
model that dies, a checker that edits files, and a late edit that breaks a deliverable. A scripted model proves the
plumbing only; it says nothing about engineering quality.

Google's own check, from a clone of `google-research/ple`:

```bash
uv run python -m kit check ../signoff
```

## Practice runs on the public dev set

`.github/workflows/dev-run.yml` runs dev tasks with your own API key on GitHub's free runners, grades them with the
official evaluator and saves scores on the `results` branch. It needs two repository secrets, `HF_TOKEN` and
`GEMINI_API_KEY`. Start it from the Actions tab.

**Mind the daily limit of a free key.** Google counts requests per day for each model; AI Studio shows your numbers on
its rate limit page. Every step of the agent is one request, and the organisers' own published run needed 75 for a
typical task (21 to 159). Users reported in late 2026 that free keys allow about 500 requests a day on the Flash-Lite
models and about 20 on larger ones. So the workflow starts with Flash-Lite and five tasks at a time. A task that a
daily limit interrupts is marked and never counted as a score. Start the workflow again with the same label after the
reset (midnight Pacific time); finished tasks are skipped.

## Before submitting

1. Check that `model_api` in `submission.yaml` is on the contest's list of sponsored models. On 25 December 2026
   Google's kit listed Gemini Helium, but the contest's own pages had not confirmed it. The safe alternative is one
   line: `model_api: google-cloud/gemini-4-hydrogen`.
2. Run **Finalize entry** from the Actions tab with the label to submit. It copies those files into `artifacts/`, runs
   the kit's review and prints the 40-character commit code.
3. Draw the figures with `python tools/figures.py --results RESULTS --label LABEL`, and check the numbers that the
   write-up quotes from the public leaderboard with `python tools/compare_boards.py`.

## Settings

All in `signoff/settings.py`; override them under `env:` in `submission.yaml`.

| Setting | Default | Meaning |
|---|---|---|
| `MAKER_EFFORT`, `CHECKER_EFFORT` | `high` | Reasoning effort of each role |
| `CHECK_ROUNDS` | `1` | Independent checks; `0` turns the checker off |
| `USE_INDEX`, `USE_LEDGER`, `USE_GATE` | on | Turn a part off to measure what it is worth |
| `MAX_USD` | `12` | Wrap up a task at this list-price cost |
| `SECONDS_BETWEEN_CALLS` | `0` | Pacing for rate-limited keys |

## Fair play

- `tests/test_rules.py` fails if the harness names a dev task, its project or its folders.
- The prompts tell both engineers not to look for graders, tests or answer files.
- Scores are only read from the evaluator's own `results.json`. The model and the judge are recorded with each.

## Credits

`upstream/` holds two unmodified files from Google's competition kit (Apache-2.0): the protocol client and the
streaming engine. Everything in `signoff/` is this entry's own work. See `NOTICE`.
