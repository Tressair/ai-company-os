# Milestone 5 restart acceptance

Test: `services/api/tests/test_m5_restart_acceptance.py`. Run from `services/api`:
`REQUIRE_POSTGRES_TESTS=1 TEST_DATABASE_URL=<…/aico_test> M5_ACCEPTANCE_REPORT=<file> uv run pytest -q -s tests/test_m5_restart_acceptance.py`.
The database name must contain `test` (the suite drops its tables). Never point it at `aico`.

Setup: the real durable queue in queue mode; mock models through the real spend meter (made-up price, $0 real);
the real Developer path (Claude Code runner and gitflow) against a local bare git repository, with the Claude
Code CLI, `gh` and Docker faked. Nothing reaches the network; no n8n, no Shopify, no provider.
Scenario: the worker is killed at the start of the QA step, after the Developer opened its draft PR. The founder
pauses; the dead worker's lease expires and is recovered; workers poll while paused; the founder resumes; a new
worker finishes the request. Then a second request is left mid-step by a killed worker, a third is queued, and
the founder presses the emergency stop.

Each line fails if its check fails (checked by breaking the emergency stop on purpose: line 6 turned FAIL).

## Run on 2026-12-06: fresh throwaway `aico_test` (PostgreSQL 16 + pgvector), `REQUIRE_POSTGRES_TESTS=1`
Full suite on this branch: 304 passed, 0 failed, 1 skipped (expected: `test_job_scheduler_health.py:196`).

```
Milestone 5 restart acceptance (postgresql, mock models, throwaway database)
1. PASS - job resumes where it stopped: killed at qa (state at kill {'root': 'in_progress', 'research': 'done', 'build': 'done', 'qa': 'in_progress'}); after restart {'research': 'done', 'build': 'done', 'qa': 'done', 'root': 'review'}; Developer ran 1x, plan 1x, research 1x, qa recovered 1x
2. PASS - spend counted once: 3 priced rows ['plan', 'qa', 'research'] for 3 mock calls, total $0.15 (expected $0.15), 0 stuck reservations, 1 $0 Developer rows
3. PASS - pause holds, resume works: while paused: 4/4 polls claimed nothing, steps unchanged True, no new spend True; after resume: ['finished', 'finished'], request review
4. PASS - QA result recorded: review.recorded on the Developer's work: ['PASS']; qa step done
5. PASS - exactly one draft PR: gh pr create 1x (draft), agent branches ['agent/req-1-build'], PR artifacts 1, main untouched True
6. PASS - emergency stop holds everything: stop -> paused=True, cancelled [4], running [3]; after lease expiry 1 job requeued but 4/4 polls claimed nothing; no new model calls, spend, git or task starts True; request 9 job cancelled, request 5 frozen at research=in_progress
```

The same six lines also pass on SQLite (`uv run pytest -q tests/test_m5_restart_acceptance.py` without `TEST_DATABASE_URL`).
