"""LLM meeting notes: Gemini reads the transcript and writes the summary, chapters and action items.

Returns the same `GeneratedNotes` shape as the built-in generator in `notes.py`, which stays as the
fallback: without a GEMINI_API_KEY, or whenever Gemini fails or returns unusable output, the meeting
still gets notes. `generate()` reports which engine produced them ("gemini" or "basic").
"""

import logging
from datetime import date

from app import gemini, notes
from app.notes import GeneratedActionItem, GeneratedNotes, GeneratedTopic, Line

logger = logging.getLogger("app.ai_notes")

ENGINE_GEMINI = "gemini"
ENGINE_BASIC = "basic"

MAX_TRANSCRIPT_CHARS = 120_000  # keeps latency and free-tier token use bounded for very long meetings
MAX_NOTES, MAX_KEYWORDS, MAX_CHAPTERS, MAX_ACTION_ITEMS = 6, 8, 10, 10

SYSTEM = """You are the note-taker for a meeting-notes app. You read a meeting transcript and write
accurate, concise notes for the people who attended. Only use facts stated in the transcript; never
invent names, numbers, dates or decisions. Write in the same language as the transcript."""

SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "overview": {
            "type": "STRING",
            "description": "2-4 sentences: who met, what they discussed and what they decided.",
        },
        "notes": {
            "type": "ARRAY",
            "description": "3-6 key points, decisions or numbers, each attributed to the person who said it.",
            "items": {
                "type": "OBJECT",
                "properties": {"speaker": {"type": "STRING"}, "note": {"type": "STRING"}},
                "required": ["speaker", "note"],
            },
        },
        "keywords": {
            "type": "ARRAY",
            "description": "3-8 short topic keywords (1-3 words each), most important first.",
            "items": {"type": "STRING"},
        },
        "chapters": {
            "type": "ARRAY",
            "description": "The meeting split into 2-8 consecutive chapters in time order.",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "title": {"type": "STRING", "description": "Short chapter title, 2-6 words."},
                    "summary": {"type": "STRING", "description": "One sentence on what was covered."},
                    "start_seconds": {"type": "NUMBER"},
                    "end_seconds": {"type": "NUMBER"},
                },
                "required": ["title", "summary", "start_seconds", "end_seconds"],
            },
        },
        "action_items": {
            "type": "ARRAY",
            "description": "Concrete follow-up tasks someone committed to or was asked to do. Empty if none.",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "task": {"type": "STRING", "description": "Starts with a verb, e.g. 'Send the revised quote to Acme'."},
                    "assignee": {
                        "type": "STRING",
                        "nullable": True,
                        "description": "Full name of the attendee who owns it, or null if unclear or the whole team.",
                    },
                    "due_date": {
                        "type": "STRING",
                        "nullable": True,
                        "description": "YYYY-MM-DD if a deadline was mentioned, resolved against the meeting date; else null.",
                    },
                    "timestamp_seconds": {"type": "NUMBER", "description": "When in the meeting it came up."},
                },
                "required": ["task", "timestamp_seconds"],
            },
        },
    },
    "required": ["overview", "notes", "keywords", "chapters", "action_items"],
}


def _clock(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}" if seconds >= 3600 else f"{seconds // 60:02d}:{seconds % 60:02d}"


def format_transcript(lines: list[Line], max_chars: int = MAX_TRANSCRIPT_CHARS) -> str:
    """`[mm:ss | 125s] Speaker: text` lines. Very long transcripts keep the start and the end."""
    rendered = [f"[{_clock(line.start)} | {int(line.start)}s] {line.speaker}: {line.text.strip()}" for line in lines]
    text = "\n".join(rendered)
    if len(text) <= max_chars:
        return text
    head, tail = int(max_chars * 0.7), int(max_chars * 0.3)
    return f"{text[:head]}\n[… middle of the transcript omitted for length …]\n{text[-tail:]}"


def _people(lines: list[Line], attendee_names: dict[int, str]) -> dict[int, str]:
    people = dict(attendee_names)
    for line in lines:
        if line.speaker_id is not None:
            people.setdefault(line.speaker_id, line.speaker)
    return people


def _match_person(name: str | None, people: dict[int, str]) -> int | None:
    """Map a name Gemini wrote to a participant id: exact full name first, then a unique first name."""
    name = (name or "").strip().lower()
    if not name:
        return None
    for pid, full in people.items():
        if full.strip().lower() == name:
            return pid
    first = name.split()[0]
    matches = [pid for pid, full in people.items() if full.split() and full.split()[0].lower() == first]
    return matches[0] if len(matches) == 1 else None


def _seconds(value: object, upper: float) -> float:
    try:
        seconds = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    return min(max(seconds, 0.0), upper)


def _parse_date(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value).strip()[:10]) if value else None
    except ValueError:
        return None


def _clean(value: object, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _to_notes(data: dict, lines: list[Line], people: dict[int, str]) -> GeneratedNotes:
    """Validate Gemini's JSON and convert it. Raises ValueError when the essentials are missing."""
    overview = _clean(data.get("overview"), 1200)
    if not overview:
        raise ValueError("Gemini returned no overview")
    last = max(line.end for line in lines)

    bullet_points = []
    for item in (data.get("notes") or [])[:MAX_NOTES]:
        note = _clean(item.get("note") if isinstance(item, dict) else item, 300)
        speaker = _clean(item.get("speaker"), 80) if isinstance(item, dict) else ""
        if note:
            bullet_points.append(f"{speaker}: {note}" if speaker else note)

    keywords: list[str] = []
    for keyword in data.get("keywords") or []:
        keyword = _clean(keyword, 40)
        if keyword and keyword.lower() not in {k.lower() for k in keywords}:
            keywords.append(keyword[:1].upper() + keyword[1:])
    keywords = keywords[:MAX_KEYWORDS]

    topics = []
    for chapter in (data.get("chapters") or [])[:MAX_CHAPTERS]:
        if not isinstance(chapter, dict) or not _clean(chapter.get("title"), 255):
            continue
        start = _seconds(chapter.get("start_seconds"), last)
        end = max(_seconds(chapter.get("end_seconds"), last), start)
        topics.append(GeneratedTopic(_clean(chapter["title"], 255), _clean(chapter.get("summary"), 600), start, end))
    topics.sort(key=lambda t: t.start_time)

    action_items = []
    seen: set[str] = set()
    for item in (data.get("action_items") or [])[:MAX_ACTION_ITEMS]:
        task = _clean(item.get("task"), 500) if isinstance(item, dict) else ""
        if not task or task.lower() in seen:
            continue
        seen.add(task.lower())
        action_items.append(
            GeneratedActionItem(
                text=task,
                assignee_id=_match_person(item.get("assignee"), people),
                timestamp=_seconds(item.get("timestamp_seconds"), last),
                due_date=_parse_date(item.get("due_date")),
            )
        )

    return GeneratedNotes(overview, bullet_points, keywords, topics, action_items)


def _with_gemini(lines: list[Line], meeting_day: date, attendee_names: dict[int, str]) -> GeneratedNotes:
    people = _people(lines, attendee_names)
    prompt = (
        f"Meeting date: {meeting_day.isoformat()} ({meeting_day.strftime('%A')}). "
        "Resolve relative deadlines such as 'by Friday' against this date.\n"
        f"Attendees: {', '.join(sorted(set(people.values()))) or 'unknown'}\n"
        "Each transcript line starts with [clock time | seconds from the start]. Use those seconds for "
        "chapter boundaries and action-item timestamps.\n\n"
        f"Transcript:\n{format_transcript(lines)}"
    )
    data = gemini.generate_json(prompt, SCHEMA, system=SYSTEM)
    generated = _to_notes(data, lines, people)
    if not generated.topics:  # the outline is optional for Gemini; the built-in chaptering fills the gap
        generated.topics = notes.generate_notes(lines, meeting_day, attendee_names).topics
    return generated


def generate(lines: list[Line], meeting_day: date, attendee_names: dict[int, str]) -> tuple[GeneratedNotes, str]:
    """Notes for a transcript and the engine that wrote them. Never raises for an LLM problem."""
    lines = sorted((line for line in lines if line.text.strip()), key=lambda line: line.start)
    if lines and gemini.is_configured():
        try:
            return _with_gemini(lines, meeting_day, attendee_names), ENGINE_GEMINI
        except (gemini.GeminiError, ValueError, TypeError, KeyError, AttributeError) as error:
            logger.warning("Gemini notes failed, using the built-in generator instead: %s", error)
    return notes.generate_notes(lines, meeting_day, attendee_names), ENGINE_BASIC
