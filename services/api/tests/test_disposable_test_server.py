"""The test suite refuses a PostgreSQL server that also holds a real database (conftest._shared_server)."""
from contextlib import contextmanager
from types import SimpleNamespace

import conftest


class _Server:
    def __init__(self, port: int, databases: list[str]):
        self.url = SimpleNamespace(host="127.0.0.1", port=port)
        self.queries = 0
        self._dbs = databases

    @contextmanager
    def connect(self):
        server = self

        class Conn:
            def exec_driver_sql(self, sql):
                server.queries += 1
                return [(d,) for d in server._dbs
                        if d != "postgres" and "test" not in d.lower()]
        yield Conn()


def test_a_server_with_a_live_database_is_refused():
    msg = conftest._shared_server(_Server(55001, ["postgres", "aico", "aico_test", "aico_bridge_test"]))
    assert "refusing" in msg and "aico" in msg and "aico_test" not in msg


def test_a_server_with_only_test_databases_is_allowed_and_checked_once():
    server = _Server(55002, ["postgres", "aico_ci_test"])
    assert conftest._shared_server(server) == ""
    assert conftest._shared_server(server) == ""
    assert server.queries == 1
