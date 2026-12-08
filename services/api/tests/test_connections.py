"""Command Center integration pages: Obsidian, GitHub, tools and connections (all read-only)."""
import os
import time

from sqlalchemy import func, select

from app import brain
from app.config import settings
from app.models import Artifact, AuditLog, Task


def _note(rel: str, title: str, body: str) -> None:
    path = settings.brain_dir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(brain.render({"title": title, "kind": "note"}, body), encoding="utf-8")


def test_obsidian_shows_folders_pending_notes_and_sync_history(client, db):
    _note("Notes/A.md", "A", "Alpha.")
    _note("Decisions/B.md", "B", "Beta.")
    _note("Templates/T.md", "T", "skipped by the sync")  # same skip rules as the sync
    before = client.get("/connections/obsidian").json()
    assert before["vault"]["exists"] is True and before["vault"]["name"] == "Company-Brain"
    assert before["vault"]["notes"] == 2
    assert {f["name"]: f["notes"] for f in before["vault"]["folders"]} == {"Decisions": 1, "Notes": 1}
    assert before["pending_sync"]["new_count"] == 2 and before["syncs"] == []

    assert client.post("/brain/sync").status_code == 200
    after = client.get("/connections/obsidian").json()
    assert after["pending_sync"] == {"new": [], "new_count": 0, "edited_since_sync": 0, "missing": 0}
    assert after["syncs"][0]["ok"] is True and after["index"]["docs"] >= 2
    assert {r["path"] for r in after["recent"]} >= {"Notes/A.md", "Decisions/B.md"}

    # edited in Obsidian after the sync, a new note, and a deleted one
    a = settings.brain_dir / "Notes/A.md"
    a.write_text(a.read_text(encoding="utf-8") + "\nMore.", encoding="utf-8")
    future = time.time() + 120
    os.utime(a, (future, future))
    _note("Notes/C.md", "C", "Gamma.")
    (settings.brain_dir / "Decisions/B.md").unlink()
    pending = client.get("/connections/obsidian").json()["pending_sync"]
    assert pending == {"new": ["Notes/C.md"], "new_count": 1, "edited_since_sync": 1, "missing": 1}


def test_note_written_by_the_system_after_a_sync_is_not_counted_as_edited(client):
    _note("Notes/A.md", "A", "Alpha.")
    assert client.post("/brain/sync").status_code == 200
    time.sleep(0.05)
    r = client.post("/brain/notes", json={"kind": "decision", "title": "Use pgvector", "body": "Search runs here."})
    assert r.status_code == 201  # written and indexed at once by the system
    pending = client.get("/connections/obsidian").json()["pending_sync"]
    assert pending == {"new": [], "new_count": 0, "edited_since_sync": 0, "missing": 0}


def test_obsidian_never_returns_the_full_vault_path(client):
    body = client.get("/connections/obsidian").text
    assert str(settings.brain_dir.parent) not in body and str(settings.brain_dir.parent).replace("\\", "\\\\") not in body


def test_github_lists_agent_pull_requests_once_with_qa_result(client, db):
    root = client.post("/requests", json={"text": "Build the form [mock:qa-fail-once]"}).json()
    steps = {t.step_key: t for t in db.scalars(select(Task).where(Task.root_id == root["id"]))}
    url = "https://github.com/example/repo/pull/1"
    db.add(Artifact(task_id=steps["build"].id, kind="pull_request", uri=url))
    db.add(Artifact(task_id=steps["build#2"].id, kind="pull_request", uri=url))  # rework updates the same PR
    db.add(Artifact(task_id=steps["build"].id, kind="file", uri="index.html"))  # not a PR
    db.commit()
    g = client.get("/connections/github").json()
    assert len(g["pull_requests"]) == 1
    pr = g["pull_requests"][0]
    assert pr["url"] == url and pr["project"] == "os" and pr["base"] == "main"
    assert pr["branch"] == f"agent/req-{root['id']}-build"
    assert pr["step"]["key"] == "build#2" and pr["request"]["id"] == root["id"]
    assert pr["qa"]["verdict"] == "PASS" and pr["qa"]["round"] == 2  # the round-2 review passed
    assert {p["key"]: p["pull_requests"] for p in g["projects"]}["os"] == 1
    assert set(g["tools"]) == {"git", "gh", "token"}


def test_github_without_pull_requests_is_empty(client):
    g = client.get("/connections/github").json()
    assert g["pull_requests"] == [] and {p["key"] for p in g["projects"]} >= {"os", "tressair"}


def test_tools_reports_key_state_but_never_key_values(client, monkeypatch):
    from pydantic import SecretStr
    secret = "sk-test-should-never-appear-0123456789"
    monkeypatch.setattr(settings, "anthropic_api_key", SecretStr(secret))
    t = client.get("/connections/tools")
    assert secret not in t.text
    data = t.json()
    by_name = {i["name"]: i for i in data["integrations"]}
    assert by_name["anthropic"]["key_set"] is True and by_name["openai"]["key_set"] is False
    assert by_name["anthropic"]["state"] == "simulated"  # tests run with mock agents
    agents = {a["key"]: a for a in data["agents"]}
    assert {a["name"]: a["risk"] for a in agents["developer"]["actions"]}["deploy"] == "irreversible"
    assert "no MCP servers" in agents["developer"]["tool"]
    assert data["mcp_servers"] == [] and data["model_mode"] == "mock"


def test_tools_live_mode_shows_missing_key(client, monkeypatch):
    monkeypatch.setattr(settings, "model_mode", "live")
    agents = {a["key"]: a for a in client.get("/connections/tools").json()["agents"]}
    assert agents["research"]["state"] == "missing key"  # live mode, but no Anthropic key in tests


def test_integration_pages_are_read_only_and_need_sign_in(client, db):
    audit_before = db.scalar(select(func.count()).select_from(AuditLog))
    for path in ("/connections/obsidian", "/connections/github", "/connections/tools"):
        assert client.get(path).status_code == 200
        assert client.get(path, headers={"Authorization": ""}).status_code == 401
    assert db.scalar(select(func.count()).select_from(AuditLog)) == audit_before  # nothing recorded or changed
