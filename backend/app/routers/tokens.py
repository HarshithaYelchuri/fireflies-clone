"""Personal access tokens, used to connect Claude (or any MCP client) to the /mcp endpoint."""

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import auth, models, schemas
from app.database import get_db

router = APIRouter(prefix="/api/tokens", tags=["access tokens"])

MAX_TOKENS_PER_USER = 10


@router.get("", response_model=list[schemas.ApiTokenOut])
def list_tokens(user: models.User = Depends(auth.get_current_user), db: Session = Depends(get_db)):
    return db.scalars(
        select(models.ApiToken).where(models.ApiToken.user_id == user.id).order_by(models.ApiToken.id.desc())
    ).all()


@router.post("", response_model=schemas.ApiTokenCreated, status_code=status.HTTP_201_CREATED)
def create_token(
    payload: schemas.ApiTokenCreate,
    user: models.User = Depends(auth.get_current_user),
    db: Session = Depends(get_db),
):
    count = db.scalar(select(func.count()).select_from(models.ApiToken).where(models.ApiToken.user_id == user.id))
    if count >= MAX_TOKENS_PER_USER:
        raise HTTPException(status.HTTP_409_CONFLICT, f"You can have up to {MAX_TOKENS_PER_USER} tokens. Revoke one first.")
    row, token = auth.create_api_token(db, user, payload.name)
    return schemas.ApiTokenCreated(**schemas.ApiTokenOut.model_validate(row).model_dump(), token=token)


@router.delete("/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_token(token_id: int, user: models.User = Depends(auth.get_current_user), db: Session = Depends(get_db)):
    row = db.get(models.ApiToken, token_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Token {token_id} not found")
    db.delete(row)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
