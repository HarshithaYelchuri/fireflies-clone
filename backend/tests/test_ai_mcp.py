"""Gemini notes (with fallback), task prompts, personal access tokens and the MCP server.

Gemini is never called for real: `app.gemini._post` is replaced with a fake.
"""

import io
import json
import urllib.error
from dataclasses import replace

import pytest
from sqlalchemy import create_engine, inspect, text

from app.config import settings
from app.database import init_db

NEW_MEETING = {
    "title": "Launch planning",
    "started_at": "2026-10-01T15:00:00Z",  # a Thursday
    "platform": "google_meet",
    "participants": [
        {"name": "Priya Raman", "email": "priya@lumenlabs.io", "role": "host"},
        {"name": "Ben Okafor", "email": "ben.okafor@example.com"},
    ],
    "transcript": [
        {"speaker_name": "Priya Raman", "start_time": 0, "text": "We're moving the launch to October twentieth."},
        {"speaker_name": "Ben Okafor", "start_time": 4, "text": "I'll send the revised budget to finance by Saturday."},
        {"speaker_name": "Priya Raman", "start_time": 9, "text": "Great, someone should also book the venue."},
    ],
}

GEMINI_NOTES = {
    "overview": "Priya and Ben moved the launch to October 20 and agreed on budget follow-ups.",
    "notes": [{"speaker": "Priya Raman", "note": "Launch moves to October 20."}],
    "keywords": ["launch plan", "Launch Plan", "budget"],
    "chapters": [{"title": "Launch date", "summary": "The new launch date.", "start_seconds": 0, "end_seconds": 9999}],
    "action_items": [
        {"task": "Send the revised budget to finance", "assignee": "Ben", "due_date": "2026-10-03", "timestamp_seconds": 4},
        {"task": "Book the venue", "assignee": "Nobody Here", "due_date": "soon", "timestamp_seconds": -5},
    ],
}


def gemini_answer(text_or_data) -> dict:
    text_value = text_or_data if isinstance(text_or_data, str) else json.dumps(text_or_data)
    # A "thought" part first, as thinking models send: it must be ignored.
    parts = [{"text": "thinking…", "thought": True}, {"text": text_value}]
    return {"candidates": [{"content": {"parts": parts}, "finishReason": "STOP"}]}


@pytest.fixture()
def gemini_on(monkeypatch):
    """Configure Gemini and record the requests sent to it. Set `fake.answer` (or `fake.error`) per test."""

    class Fake:
        def __init__(self):
            self.answer: object = GEMINI_NOTES
            self.errors: list[Exception] = []
            self.requests: list[tuple[str, dict]] = []

    fake = Fake()
    monkeypatch.setattr("app.gemini.settings", replace(settings, gemini_api_key="test-key", gemini_model="test-model"))
    monkeypatch.setattr("app.gemini.time.sleep", lambda _s: None)

    def fake_post(url, body):
        fake.requests.append((url, body))
        if fake.errors:
            raise fake.errors.pop(0)
        return gemini_answer(fake.answer)

    monkeypatch.setattr("app.gemini._post", fake_post)
    return fake


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://gemini", code, "error", {}, io.BytesIO(b'{"error": "nope"}'))


# ── Notes ───────────────────────────────────────────────────────────────────


def test_notes_use_builtin_generator_without_a_key(client):
    meeting = client.post("/api/meetings", json=NEW_MEETING).json()
    assert meeting["summary"]["generated_by"] == "basic"
    assert meeting["summary"]["overview"] and meeting["topics"]
    assert client.get("/api/ai/status").json() == {"notes_engine": "basic", "model": None}


def test_gemini_writes_the_notes(client, gemini_on):
    meeting = client.post("/api/meetings", json=NEW_MEETING).json()
    ben = next(p for p in meeting["participants"] if p["name"] == "Ben Okafor")

    summary = meeting["summary"]
    assert summary["generated_by"] == "gemini"
    assert summary["overview"] == GEMINI_NOTES["overview"]
    assert summary["bullet_points"] == ["Priya Raman: Launch moves to October 20."]
    assert summary["keywords"] == ["Launch plan", "Budget"]  # de-duplicated, capitalised

    [chapter] = meeting["topics"]
    assert chapter["start_time"] == 0 and chapter["end_time"] <= 20  # clamped to the transcript

    budget, venue = sorted(meeting["action_items"], key=lambda a: a["id"])
    assert (budget["assignee_id"], budget["due_date"], budget["timestamp"]) == (ben["id"], "2026-10-03", 4)
    assert (venue["assignee_id"], venue["due_date"], venue["timestamp"]) == (None, None, 0)

    url, body = gemini_on.requests[0]
    assert url.endswith("/models/test-model:generateContent")
    prompt = body["contents"][0]["parts"][0]["text"]
    assert "2026-10-01 (Thursday)" in prompt and "Ben Okafor: I'll send the revised budget" in prompt
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert client.get("/api/ai/status").json() == {"notes_engine": "gemini", "model": "test-model"}


@pytest.mark.parametrize(
    "failure",
    [
        {"errors": [http_error(429)]},  # free-tier quota used up
        {"errors": [http_error(503), http_error(503)]},  # outage that outlasts the retry
        {"errors": [urllib.error.URLError("dns")]},  # network problem
        {"answer": "not json"},
        {"answer": {"overview": ""}},  # missing essentials
    ],
)
def test_gemini_failures_fall_back_to_builtin_notes(client, gemini_on, failure):
    gemini_on.errors = list(failure.get("errors", []))
    gemini_on.answer = failure.get("answer", GEMINI_NOTES)
    meeting = client.post("/api/meetings", json=NEW_MEETING)
    assert meeting.status_code == 201
    assert meeting.json()["summary"]["generated_by"] == "basic"
    assert meeting.json()["summary"]["overview"]


def test_gemini_retries_once_on_a_server_error(client, gemini_on):
    gemini_on.errors = [http_error(503)]
    meeting = client.post("/api/meetings", json=NEW_MEETING).json()
    assert meeting["summary"]["generated_by"] == "gemini"
    assert len(gemini_on.requests) == 2


def test_regenerating_notes_uses_gemini_and_keeps_tasks(client, gemini_on):
    created = client.post("/api/meetings", json=NEW_MEETING).json()
    tasks_before = [a["id"] for a in created["action_items"]]
    gemini_on.answer = {**GEMINI_NOTES, "overview": "Second pass."}
    regenerated = client.post(f"/api/meetings/{created['id']}/generate-notes").json()
    assert regenerated["summary"]["overview"] == "Second pass."
    assert [a["id"] for a in regenerated["action_items"]] == tasks_before


def test_older_databases_get_the_generated_by_column(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as connection:  # a summaries table from before the column existed
        connection.execute(text("CREATE TABLE summaries (id INTEGER PRIMARY KEY, meeting_id INTEGER, overview TEXT)"))
    init_db(engine)
    init_db(engine)  # idempotent
    assert "generated_by" in {c["name"] for c in inspect(engine).get_columns("summaries")}


# ── Task prompts ────────────────────────────────────────────────────────────


def first_task(client) -> dict:
    return client.get("/api/action-items").json()[0]


def test_task_prompt_template_without_a_key(client):
    task = first_task(client)
    response = client.post(f"/api/action-items/{task['id']}/prompt")
    assert response.status_code == 200
    body = response.json()
    assert body["generated_by"] == "basic"
    assert task["text"] in body["prompt"] and task["meeting_title"] in body["prompt"]
    assert "## What I need from you" in body["prompt"]


def test_task_prompt_written_by_gemini(client, gemini_on):
    task = first_task(client)
    gemini_on.answer = "## Context\nI'm preparing the launch…"
    body = client.post(f"/api/action-items/{task['id']}/prompt").json()
    assert body == {"prompt": "## Context\nI'm preparing the launch…", "generated_by": "gemini"}
    sent = gemini_on.requests[0][1]["contents"][0]["parts"][0]["text"]
    assert task["text"] in sent and "Transcript around the moment" in sent


def test_task_prompt_falls_back_when_gemini_fails(client, gemini_on):
    gemini_on.errors = [http_error(429)]
    body = client.post(f"/api/action-items/{first_task(client)['id']}/prompt").json()
    assert body["generated_by"] == "basic" and "## Task" in body["prompt"]


def test_task_prompt_for_missing_task(client):
    assert client.post("/api/action-items/99999/prompt").status_code == 404


# ── Access tokens ───────────────────────────────────────────────────────────


def test_access_tokens_lifecycle(client):
    created = client.post("/api/tokens", json={"name": "Claude Code"})
    assert created.status_code == 201
    token = created.json()
    assert token["token"].startswith("hai_") and token["prefix"] == token["token"][:8]

    listed = client.get("/api/tokens").json()
    assert [t["name"] for t in listed] == ["Claude Code"] and "token" not in listed[0]

    assert client.delete(f"/api/tokens/{token['id']}").status_code == 204
    assert client.get("/api/tokens").json() == []
    assert client.delete(f"/api/tokens/{token['id']}").status_code == 404


def test_tokens_are_private_to_their_owner(client):
    token_id = client.post("/api/tokens", json={}).json()["id"]
    other = client.post("/api/auth/signup", json={"name": "Other", "email": "other@example.com", "password": "password123"}).json()
    as_other = {"Authorization": f"Bearer {other['token']}"}
    assert client.get("/api/tokens", headers=as_other).json() == []
    assert client.delete(f"/api/tokens/{token_id}", headers=as_other).status_code == 404


def test_tokens_require_sign_in(client):
    assert client.get("/api/tokens", headers={"Authorization": ""}).status_code == 401


# ── MCP server ──────────────────────────────────────────────────────────────


@pytest.fixture()
def mcp(client):
    """Call the MCP endpoint with a fresh personal access token: mcp("tools/list", {...})."""
    token = client.post("/api/tokens", json={"name": "test"}).json()["token"]
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"}
    counter = iter(range(1, 1000))

    def call(method: str, params: dict | None = None, *, raw: bool = False):
        response = client.post("/mcp", json={"jsonrpc": "2.0", "id": next(counter), "method": method, "params": params or {}}, headers=headers)
        return response if raw else response.json()

    call.headers = headers
    return call


def tool(mcp, name: str, **arguments):
    result = mcp("tools/call", {"name": name, "arguments": arguments})["result"]
    text_value = result["content"][0]["text"]
    if result["isError"]:
        return {"error": text_value}
    try:
        return json.loads(text_value)
    except json.JSONDecodeError:
        return text_value


def test_mcp_requires_a_personal_access_token(client):
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    assert client.post("/mcp", json=message, headers={"Authorization": ""}).status_code == 401
    # A web sign-in session isn't accepted: MCP clients get their own revocable tokens.
    session = client.headers["Authorization"]
    response = client.post("/mcp", json=message, headers={"Authorization": session})
    assert response.status_code == 401 and "Bearer" in response.headers["www-authenticate"]


def test_mcp_initialize_negotiates_the_protocol_version(mcp):
    init = mcp("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}})
    assert init["result"]["protocolVersion"] == "2025-06-18"
    assert init["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert init["result"]["serverInfo"]["name"] == "hersheys-ai"
    assert mcp("initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"] == "2025-11-25"


def test_mcp_notifications_get_202(client, mcp):
    response = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=mcp.headers)
    assert response.status_code == 202 and response.content == b""


def test_mcp_lists_tools_with_schemas(mcp):
    tools = {t["name"]: t for t in mcp("tools/list")["result"]["tools"]}
    assert set(tools) == {"list_tasks", "search_meetings", "get_meeting", "get_task_prompt", "set_task_status"}
    assert tools["get_meeting"]["inputSchema"]["required"] == ["meeting_id"]
    assert tools["set_task_status"]["annotations"]["readOnlyHint"] is False


def test_mcp_list_tasks_returns_my_open_tasks(client, mcp):
    me = client.get("/api/auth/me").json()["participant_id"]
    expected = {t["id"] for t in client.get("/api/action-items", params={"assignee_id": me, "completed": False}).json()}
    result = tool(mcp, "list_tasks")
    assert expected and {t["id"] for t in result["tasks"]} == expected
    everyone = tool(mcp, "list_tasks", assigned_to_me=False, include_completed=True, limit=200)
    assert everyone["count"] == len(client.get("/api/action-items").json())


def test_mcp_list_tasks_explains_when_no_participant_matches(client):
    other = client.post("/api/auth/signup", json={"name": "New Hire", "email": "new@example.com", "password": "password123"}).json()
    as_new = {"Authorization": f"Bearer {other['token']}"}
    token = client.post("/api/tokens", json={}, headers=as_new).json()["token"]
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_tasks", "arguments": {}}}
    result = client.post("/mcp", json=message, headers={"Authorization": f"Bearer {token}"}).json()["result"]
    assert result["isError"] and "assigned_to_me=false" in result["content"][0]["text"]


def test_mcp_search_and_get_meeting(mcp):
    found = tool(mcp, "search_meetings", query="sticky sessions")
    assert [m["title"] for m in found["meetings"]] == ["Weekly Engineering Standup"]
    meeting = tool(mcp, "get_meeting", meeting_id=found["meetings"][0]["id"], include_transcript=True)
    assert meeting["overview"] and meeting["chapters"] and meeting["tasks"]
    assert meeting["transcript"][0].startswith("[00:")
    assert "transcript" not in tool(mcp, "get_meeting", meeting_id=meeting["id"])


def test_mcp_task_prompt_and_status(client, mcp):
    task = first_task(client)
    brief = tool(mcp, "get_task_prompt", task_id=task["id"])
    assert isinstance(brief, str) and task["text"] in brief

    updated = tool(mcp, "set_task_status", task_id=task["id"], completed=not task["is_completed"])
    assert updated["updated"]["done"] is (not task["is_completed"])
    assert client.get(f"/api/action-items/{task['id']}").json()["is_completed"] is (not task["is_completed"])


def test_mcp_tool_errors_are_reported_to_the_model(mcp):
    assert "not found" in tool(mcp, "get_meeting", meeting_id=99999)["error"]
    assert "Invalid arguments" in tool(mcp, "get_meeting")["error"]
    assert "Invalid arguments" in tool(mcp, "list_tasks", surprise=True)["error"]


def test_mcp_protocol_errors(client, mcp):
    assert mcp("tools/call", {"name": "drop_tables"})["error"]["code"] == -32602
    assert mcp("resources/list")["error"]["code"] == -32601
    assert mcp("ping")["result"] == {}
    bad = client.post("/mcp", content=b"{not json", headers={**mcp.headers, "Content-Type": "application/json"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == -32700
    assert client.get("/mcp").status_code == 405


def test_mcp_batches(client, mcp):
    batch = [{"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "method": "notifications/initialized"}]
    response = client.post("/mcp", json=batch, headers=mcp.headers).json()
    assert response == [{"jsonrpc": "2.0", "id": 1, "result": {}}]
