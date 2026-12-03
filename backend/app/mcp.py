"""MCP server: lets Claude (Claude Code, Claude Desktop) or any MCP client work with your meetings and tasks.

Implements the Model Context Protocol's Streamable HTTP transport in its stateless form: every
JSON-RPC request is a POST to /mcp and gets a single JSON response (no server-sent event stream, no
session state). Clients authenticate with a personal access token from Settings → AI & MCP:

    Authorization: Bearer hai_…

Tools: list_tasks, search_meetings, get_meeting, get_task_prompt, set_task_status.
"""

import json
import logging
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, Header, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload
from starlette.concurrency import run_in_threadpool

from app import auth, models, services, task_prompts
from app.database import get_db

logger = logging.getLogger("app.mcp")

router = APIRouter(tags=["mcp"])

SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")  # newest first
SERVER_INFO = {"name": "hersheys-ai", "title": "Hersheys.ai", "version": "1.0.0"}
INSTRUCTIONS = (
    "Hersheys.ai holds the user's meeting transcripts, AI notes and the action items (tasks) that came out "
    "of them. Use list_tasks to see what the user has to do, get_meeting for the full context of a meeting, "
    "and get_task_prompt for a ready-made brief to start working on a task. Mark tasks done with set_task_status."
)

# JSON-RPC error codes
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS = -32700, -32600, -32601, -32602


class ToolError(Exception):
    """A problem the model should see and can react to (reported as a tool result with isError)."""


# ── Tool arguments (their JSON schemas are what tools/list advertises) ──────


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ListTasksArgs(_Args):
    assigned_to_me: bool = Field(True, description="Only tasks assigned to me (matched by my account email).")
    include_completed: bool = Field(False, description="Include tasks that are already done.")
    meeting_id: int | None = Field(None, description="Only tasks from this meeting.")
    limit: int = Field(50, ge=1, le=200)


class SearchMeetingsArgs(_Args):
    query: str = Field("", description="Words to find in titles, transcripts, notes or keywords. Empty lists the latest meetings.")
    limit: int = Field(10, ge=1, le=50)


class GetMeetingArgs(_Args):
    meeting_id: int
    include_transcript: bool = Field(False, description="Also return the full transcript (can be long).")


class TaskIdArgs(_Args):
    task_id: int


class SetTaskStatusArgs(_Args):
    task_id: int
    completed: bool = Field(description="true marks the task done, false reopens it.")


# ── Helpers ─────────────────────────────────────────────────────────────────


def _clock(seconds: float | None) -> str | None:
    if seconds is None:
        return None
    seconds = int(seconds)
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _task(item: models.ActionItem) -> dict[str, Any]:
    return {
        "id": item.id,
        "task": item.text,
        "done": item.is_completed,
        "assignee": item.assignee.name if item.assignee else None,
        "due_date": item.due_date.isoformat() if item.due_date else None,
        "meeting_id": item.meeting_id,
        "meeting": item.meeting.title,
        "said_at": _clock(item.timestamp),
    }


def _my_participant_id(db: Session, user: models.User) -> int | None:
    return db.scalar(select(models.Participant.id).where(func.lower(models.Participant.email) == user.email.lower()))


def _action_item(db: Session, task_id: int) -> models.ActionItem:
    item = db.get(models.ActionItem, task_id)
    if item is None:
        raise ToolError(f"Task {task_id} not found. Use list_tasks to find task ids.")
    return item


# ── Tools ───────────────────────────────────────────────────────────────────


def list_tasks(db: Session, user: models.User, args: ListTasksArgs) -> Any:
    stmt = select(models.ActionItem).options(joinedload(models.ActionItem.meeting))
    if args.assigned_to_me:
        me = _my_participant_id(db, user)
        if me is None:
            raise ToolError(
                f"No meeting participant has this account's email ({user.email}), so no tasks are assigned to it. "
                "Call list_tasks with assigned_to_me=false to see everyone's tasks."
            )
        stmt = stmt.where(models.ActionItem.assignee_id == me)
    if not args.include_completed:
        stmt = stmt.where(models.ActionItem.is_completed.is_(False))
    if args.meeting_id is not None:
        stmt = stmt.where(models.ActionItem.meeting_id == args.meeting_id)
    stmt = stmt.order_by(models.ActionItem.due_date.is_(None), models.ActionItem.due_date, models.ActionItem.id.desc())
    items = db.scalars(stmt.limit(args.limit)).unique().all()
    return {"count": len(items), "tasks": [_task(item) for item in items]}


def search_meetings(db: Session, user: models.User, args: SearchMeetingsArgs) -> Any:
    meetings, total = services.list_meetings(
        db, q=args.query.strip() or None, participant_id=None, platform=None, starred=None,
        date_from=None, date_to=None, sort="date", order="desc", limit=args.limit, offset=0,
    )
    return {
        "total_matches": total,
        "meetings": [
            {
                "id": m.id,
                "title": m.title,
                "date": m.started_at.date().isoformat(),
                "duration_minutes": round(m.duration_seconds / 60),
                "participants": [a.participant.name for a in m.attendances],
                "overview": m.summary.overview if m.summary else None,
                "open_tasks": sum(not a.is_completed for a in m.action_items),
            }
            for m in meetings
        ],
    }


def get_meeting(db: Session, user: models.User, args: GetMeetingArgs) -> Any:
    meeting = db.get(models.Meeting, args.meeting_id)
    if meeting is None:
        raise ToolError(f"Meeting {args.meeting_id} not found. Use search_meetings to find meeting ids.")
    result: dict[str, Any] = {
        "id": meeting.id,
        "title": meeting.title,
        "started_at": meeting.started_at.isoformat(),
        "duration_minutes": round(meeting.duration_seconds / 60),
        "participants": [{"name": a.participant.name, "role": a.role} for a in meeting.attendances],
        "overview": meeting.summary.overview if meeting.summary else None,
        "key_points": list(meeting.summary.bullet_points) if meeting.summary else [],
        "keywords": list(meeting.summary.keywords) if meeting.summary else [],
        "chapters": [{"title": t.title, "summary": t.summary, "starts_at": _clock(t.start_time)} for t in meeting.topics],
        "tasks": [_task(item) for item in meeting.action_items],
    }
    if args.include_transcript:
        result["transcript"] = [
            f"[{_clock(s.start_time)}] {s.speaker.name if s.speaker else 'Unknown speaker'}: {s.text}" for s in meeting.segments
        ]
    return result


def get_task_prompt(db: Session, user: models.User, args: TaskIdArgs) -> Any:
    result = task_prompts.generate(_action_item(db, args.task_id))
    return result.prompt  # plain text: it's a brief for the model to act on


def set_task_status(db: Session, user: models.User, args: SetTaskStatusArgs) -> Any:
    item = _action_item(db, args.task_id)
    item.is_completed = args.completed
    db.commit()
    db.refresh(item)
    return {"updated": _task(item)}


class Tool:
    def __init__(self, name: str, title: str, description: str, args: type[_Args], run: Callable, *, read_only: bool = True):
        self.name, self.title, self.description, self.args, self.run, self.read_only = name, title, description, args, run, read_only

    def describe(self) -> dict[str, Any]:
        schema = self.args.model_json_schema()
        schema.pop("title", None)
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": schema,
            "annotations": {"readOnlyHint": self.read_only, "idempotentHint": True, "openWorldHint": False},
        }


TOOLS = {
    tool.name: tool
    for tool in [
        Tool("list_tasks", "List tasks", "List action items (tasks) from meetings. By default: my open tasks, soonest due first.", ListTasksArgs, list_tasks),
        Tool("search_meetings", "Search meetings", "Search meetings by words in their title, transcript or notes, newest first.", SearchMeetingsArgs, search_meetings),
        Tool("get_meeting", "Get meeting", "A meeting's notes: overview, key points, chapters, tasks and optionally the transcript.", GetMeetingArgs, get_meeting),
        Tool(
            "get_task_prompt",
            "Get task brief",
            "A ready-to-use brief for completing a task: meeting context, what was said, owner and deadline.",
            TaskIdArgs,
            get_task_prompt,
        ),
        Tool("set_task_status", "Set task status", "Mark a task done (completed=true) or reopen it (false).", SetTaskStatusArgs, set_task_status, read_only=False),
    ]
}


# ── JSON-RPC handling ───────────────────────────────────────────────────────


def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _result(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _call_tool(db: Session, user: models.User, params: dict[str, Any]) -> dict[str, Any]:
    tool = TOOLS[params["name"]]
    try:
        output = tool.run(db, user, tool.args.model_validate(params.get("arguments") or {}))
    except ValidationError as error:
        problems = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}" for e in error.errors())
        return {"content": [{"type": "text", "text": f"Invalid arguments for {tool.name}: {problems}"}], "isError": True}
    except ToolError as error:
        return {"content": [{"type": "text", "text": str(error)}], "isError": True}
    text = output if isinstance(output, str) else json.dumps(output, indent=1, ensure_ascii=False, default=str)
    return {"content": [{"type": "text", "text": text}], "isError": False}


def handle_message(db: Session, user: models.User, message: Any) -> dict[str, Any] | None:
    """Handle one JSON-RPC message. Returns the response, or None for notifications and responses."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _error(None, INVALID_REQUEST, "Expected a JSON-RPC 2.0 message")
    if "method" not in message:
        return None  # a response from the client (e.g. to a ping); nothing to answer
    msg_id, method, params = message.get("id"), message["method"], message.get("params") or {}
    if "id" not in message:
        return None  # notification, e.g. notifications/initialized
    if not isinstance(params, dict):
        return _error(msg_id, INVALID_PARAMS, "params must be an object")

    if method == "initialize":
        requested = params.get("protocolVersion")
        version = requested if requested in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
        return _result(
            msg_id,
            {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
                "instructions": INSTRUCTIONS,
            },
        )
    if method == "ping":
        return _result(msg_id, {})
    if method == "tools/list":
        return _result(msg_id, {"tools": [tool.describe() for tool in TOOLS.values()]})
    if method == "tools/call":
        if params.get("name") not in TOOLS:
            return _error(msg_id, INVALID_PARAMS, f"Unknown tool: {params.get('name')}")
        return _result(msg_id, _call_tool(db, user, params))
    return _error(msg_id, METHOD_NOT_FOUND, f"Method not found: {method}")


def _unauthorized(message: str) -> JSONResponse:
    return JSONResponse(
        _error(None, INVALID_REQUEST, message),
        status_code=status.HTTP_401_UNAUTHORIZED,
        headers={"WWW-Authenticate": 'Bearer realm="hersheys-ai"'},
    )


@router.post("/mcp")
async def mcp_endpoint(request: Request, authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    try:
        payload = json.loads(await request.body())
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JSONResponse(_error(None, PARSE_ERROR, "Invalid JSON"), status_code=status.HTTP_400_BAD_REQUEST)

    def handle() -> Response:
        user = auth.user_for_api_token(db, auth.bearer_token(authorization))
        if user is None:
            return _unauthorized("Missing or invalid access token. Create one in Hersheys.ai → Settings → AI & MCP.")
        messages = payload if isinstance(payload, list) else [payload]  # batches: older protocol versions
        responses = [r for r in (handle_message(db, user, m) for m in messages) if r is not None]
        if not responses:
            return Response(status_code=status.HTTP_202_ACCEPTED)
        return JSONResponse(responses if isinstance(payload, list) else responses[0])

    return await run_in_threadpool(handle)  # the DB work is synchronous


@router.get("/mcp")
@router.delete("/mcp")
def mcp_other_methods():
    """No server-initiated stream and no sessions in this stateless server."""
    return Response(status_code=status.HTTP_405_METHOD_NOT_ALLOWED, headers={"Allow": "POST"})
