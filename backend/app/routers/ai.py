from fastapi import APIRouter

from app import gemini, schemas

router = APIRouter(prefix="/api/ai", tags=["ai"])


@router.get("/status", response_model=schemas.AIStatusOut)
def ai_status():
    """Which engine writes notes and prompts (Gemini when GEMINI_API_KEY is set, else the built-in one)."""
    configured = gemini.is_configured()
    return {"notes_engine": "gemini" if configured else "basic", "model": gemini.model_name() if configured else None}
