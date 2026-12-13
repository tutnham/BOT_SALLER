from fastapi import APIRouter, Depends, Request
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.handlers import handle_update
from app.config import get_settings
from app.db.session import get_db
from app.telegram.deps import verify_telegram_secret_token

router = APIRouter()


@router.post("/telegram/webhook", dependencies=[Depends(verify_telegram_secret_token)])
async def webhook(request: Request, session: AsyncSession = Depends(get_db)) -> dict[str, bool]:
    try:
        payload = await request.json()
    except ValueError:
        return {"ok": True}
    if not isinstance(payload, dict):
        return {"ok": True}
    telegram = getattr(request.app.state, "telegram", None)
    if telegram is None:
        logger.error("webhook without telegram client")
        return {"ok": True}
    try:
        await handle_update(session, telegram, payload, get_settings())
    except Exception:
        logger.exception("shop webhook handler failed")
    return {"ok": True}
