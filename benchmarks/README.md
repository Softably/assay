# Assay benchmark

This benchmark checks whether Assay catches the mistakes that AI-written code really makes, and whether
feeding back only Assay's errors fixes them. Results are in [RESULTS.md](RESULTS.md).

## Setup

- **Fixtures.** Two small shop projects of about the same shape: [`fixtures/shop_cs`](fixtures/shop_cs),
  a .NET 8 console project, and [`fixtures/shop_py`](fixtures/shop_py), a Python package with
  `[tool.mypy]` in `pyproject.toml`. They contain models, repositories and error types, and no external packages.
- **Tasks.** There are 16 C# tasks in [`tasks_cs.py`](tasks_cs.py) and 16 Python tasks in [`tasks_py.py`](tasks_py.py).
  Each task asks the model to write one new file from a short written spec, for example order placement,
  CSV import, retries or money formatting.
- **Hidden tests.** Every task has tests the model never sees: C# tests use a small runner built with
  `dotnet build`, and Python tests use pytest. Every task also has a reference solution, and
  `--provider reference` checks that all references pass both Assay and the tests.
- **Prompt.** The prompt contains the fixture's full source plus the spec. The model is asked to return
  the full file, and nothing else is shown to it.

## Per (model, task)

1. The model writes the file.
2. Assay runs `assay check` over the fixture with the file in place. For C# that means Roslyn with the
   project's references; for Python it means mypy, because the project configures it.
3. The hidden tests run.
4. If Assay reported errors, the model gets the same prompt plus its previous file and **only Assay's
   error list**, never the test results. This repeats up to 2 rounds, and then the tests run again.

The summary counts:

- **Flagged & tests fail:** Assay caught a real defect.
- **Flagged but tests pass:** a false alarm, or a real problem the tests don't cover.
- **Tests fail, Assay silent:** a miss. Most of these are logic bugs that no compiler or type checker can
  see, such as wrong rounding, wrong ordering or a wrong edge case. That is the honest limit of a static checker.
- **Pass after Assay-only repair:** of the flagged tasks, how many pass the hidden tests after the repair rounds.

## Running

```powershell
python -m benchmarks.run --provider reference
python -m benchmarks.run --provider ollama --model qwen2.5-coder:7b
python -m benchmarks.run --provider gemini --model gemini-3.8-flash
python -m benchmarks.summarize
```

What the runs need:

- **Tools.** The .NET 8 SDK, plus a Python environment with mypy and pytest. Set
  `ASSAY_BENCH_TOOLS` to the folder that holds `py/Scripts`, or `ASSAY_BENCH_TEST_PYTHON` to the Python that runs pytest.
- **Gemini key.** Read from `GEMINI_API_KEY` or `~/.assay/gemini_api_key.txt`.
- **Cache.** Model replies are cached under `results/cache/`, so re-running only re-scores and never calls the model again.

## Results (2027-01-01)

Full tables: [RESULTS.md](RESULTS.md).

| Model | Tests pass, first try | Assay flagged | Real failures Assay missed | Tests pass, final |
|---|---|---|---|---|
| qwen2.5-coder:7b (Ollama, local) | 15/32 | 10 (9 real, 1 false alarm) | 8 | 18/32 |
| gemini-3.8-flash | 31/31 | 1 (false alarm) | 0 | 31/31 |
| gemini-helium | 32/32 | 0 | 0 | 32/32 |

What this shows:

- **For a small local model, Assay pays off.** Nine of qwen2.5-coder:7b's seventeen first-try failures were compile or type errors that Assay caught. Sending only Assay's errors back fixed four of them, which took the pass count from 15 to 18 with no test run in the loop.
- **Assay does not catch logic bugs.** The eight failures it missed were wrong rounding, culture formatting, a regex `$` that matched before a newline, and an email edge case. These need tests; `assay synthesize --test-project` now sends failing tests back to the model as well.
- **For frontier models, these tasks were too easy.** Both Gemini models passed everything on the first try, so here Assay only confirmed that the code was clean. Its single finding was mypy's `Missing return statement` on a retry loop whose end is never reached at runtime. That finding was a false alarm; the rewrite it triggered was harmless.
- gemini-3.8-flash stopped at the free-tier daily quota before the last task (py16), so its row covers 31 tasks.

## Limits

- 32 tasks is a small sample, and the tasks were written by the Assay authors.
- Each model was run once.
- The Gemini runs used the free tier, over two days, with server-side retries on HTTP 503.
- The tests cover the spec, not every possible defect.
