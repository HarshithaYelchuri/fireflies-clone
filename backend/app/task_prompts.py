"""Turn an action item into a ready-to-paste prompt for an AI assistant (ChatGPT, Claude, Copilot …).

The prompt carries the context the assistant would otherwise lack: what the meeting was about, what
was said around the moment the task came up, who owns it and when it's due. Gemini writes it when
configured; otherwise (or if Gemini fails) a structured template is filled in, so the feature always works.
"""

import logging
from dataclasses import dataclass

from app import gemini, models
from app.ai_notes import ENGINE_BASIC, ENGINE_GEMINI

logger = logging.getLogger("app.task_prompts")

EXCERPT_BEFORE, EXCERPT_AFTER, MAX_EXCERPT_LINES = 120.0, 90.0, 24

SYSTEM = """You write prompts that employees paste into an AI assistant (ChatGPT, Claude, Copilot or
Gemini) to get help completing a task that came out of a meeting. The prompt must give the assistant
everything it needs from the meeting, because the assistant hasn't seen it. Never invent facts that
aren't in the meeting context."""

INSTRUCTIONS = """Write the prompt for the task below.

Structure it with short markdown headings:
1. "## Context": who I am in this work (owner of the task) and the relevant background from the meeting.
2. "## Task": exactly what needs to be done, and the deadline if there is one.
3. "## Details from the meeting": the decisions, numbers, names and constraints that matter for this task.
4. "## What I need from you": the concrete output to produce (e.g. a draft email, a plan, code, a checklist),
   and ask the assistant to list any missing information as questions first.

Rules: address the assistant directly ("you"), write as the task owner ("I"), use [square-bracket
placeholders] for information the assistant will need that the meeting didn't provide, leave out
meeting chatter that doesn't matter for this task, stay under 350 words, and output only the prompt."""


@dataclass
class TaskPrompt:
    prompt: str
    engine: str  # "gemini" | "basic"


def _clock(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _excerpt(item: models.ActionItem) -> list[str]:
    """Transcript lines around the moment the task came up (or the opening lines if there's no timestamp)."""
    segments = item.meeting.segments
    if item.timestamp is not None:
        window = [s for s in segments if item.timestamp - EXCERPT_BEFORE <= s.start_time <= item.timestamp + EXCERPT_AFTER]
    else:
        window = segments[:MAX_EXCERPT_LINES]
    return [
        f"[{_clock(s.start_time)}] {s.speaker.name if s.speaker else 'Unknown speaker'}: {s.text.strip()}"
        for s in window[:MAX_EXCERPT_LINES]
    ]


def _context(item: models.ActionItem) -> dict[str, object]:
    meeting = item.meeting
    attendees = sorted(a.participant.name for a in meeting.attendances)
    return {
        "meeting": meeting.title,
        "date": meeting.started_at.strftime("%A %d %B %Y"),
        "attendees": ", ".join(attendees) or "not recorded",
        "overview": meeting.summary.overview if meeting.summary else "",
        "notes": list(meeting.summary.bullet_points) if meeting.summary else [],
        "task": item.text,
        "owner": item.assignee.name if item.assignee else "unassigned",
        "due": item.due_date.strftime("%A %d %B %Y") if item.due_date else "no deadline mentioned",
        "excerpt": _excerpt(item),
    }


def _context_block(ctx: dict[str, object]) -> str:
    notes = "\n".join(f"- {note}" for note in ctx["notes"]) or "- (none)"  # type: ignore[union-attr]
    excerpt = "\n".join(ctx["excerpt"]) or "(no transcript)"  # type: ignore[arg-type]
    return (
        f"Meeting: {ctx['meeting']} ({ctx['date']})\n"
        f"Attendees: {ctx['attendees']}\n"
        f"Meeting summary: {ctx['overview'] or '(none)'}\n"
        f"Key points:\n{notes}\n\n"
        f"Task: {ctx['task']}\nOwner: {ctx['owner']}\nDue: {ctx['due']}\n\n"
        f"Transcript around the moment the task came up:\n{excerpt}"
    )


def template_prompt(item: models.ActionItem) -> str:
    """The no-LLM prompt: the same context, laid out as a structured brief."""
    ctx = _context(item)
    excerpt = "\n".join(f"- {line}" for line in ctx["excerpt"]) or "- (no transcript)"  # type: ignore[union-attr]
    background = f"\n\n{ctx['overview']}" if ctx["overview"] else ""
    return (
        "## Context\n"
        f"I'm working on a follow-up task from the meeting \"{ctx['meeting']}\" on {ctx['date']} "
        f"(attendees: {ctx['attendees']}).{background}\n\n"
        "## Task\n"
        f"{ctx['task']}\n"
        f"Owner: {ctx['owner']}. Deadline: {ctx['due']}.\n\n"
        "## Details from the meeting\n"
        f"{excerpt}\n\n"
        "## What I need from you\n"
        "Help me complete this task. First list any information you need from me as questions. "
        "Then propose a short plan and a first draft of the deliverable."
    )


def generate(item: models.ActionItem) -> TaskPrompt:
    """A prompt for this action item. Never raises for an LLM problem."""
    if gemini.is_configured():
        try:
            text = gemini.generate_text(f"{INSTRUCTIONS}\n\n---\n{_context_block(_context(item))}", system=SYSTEM)
            return TaskPrompt(text, ENGINE_GEMINI)
        except gemini.GeminiError as error:
            logger.warning("Gemini prompt failed, using the template instead: %s", error)
    return TaskPrompt(template_prompt(item), ENGINE_BASIC)
