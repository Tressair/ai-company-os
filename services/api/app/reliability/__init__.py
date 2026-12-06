"""24-hour reliability test for Milestone 5 (docs/RELIABILITY_TEST_24H.md).

    python -m app.reliability prepare --database-url ...   # create + migrate + seed the test database
    python -m app.reliability run --profile full            # 24 h (or --profile dry: about 1 h)
    python -m app.reliability check --out <run folder>      # PASS / FAIL per criterion

Only ever runs against a database whose name contains "reliability" or "test", and only with mock agents.
"""
