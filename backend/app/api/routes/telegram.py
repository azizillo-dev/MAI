import hmac
from typing import Annotated, Any

from fastapi import APIRouter, Header, Request
from pydantic import Field
from sqlalchemy import delete, select

from app.api.deps import DB, CurrentStudent, CurrentUser, client_ip
from app.api.presenters import me_out
from app.core.errors import AppError, Forbidden, NotFound, Unauthorized
from app.models import AuthSession, Role, User
from app.schemas.auth import AuthOut, MeOut, TokensOut
from app.schemas.common import Schema
from app.services import sessions, telegram

router = APIRouter(tags=["telegram"])


class TelegramLinkOut(Schema):
    url: str


class InitDataIn(Schema):
    init_data: str = Field(max_length=4096)


DEVICE = "Telegram mini app"


def _telegram_id(init_data: str) -> int:
    telegram_id = telegram.read_init_data(init_data) if telegram.enabled() else None
    if telegram_id is None:
        raise Unauthorized("TELEGRAM_DATA_INVALID", "Sahifani yopib, botdan qayta oching")
    return telegram_id


@router.post("/auth/telegram", response_model=AuthOut)
async def telegram_sign_in(body: InitDataIn, request: Request, db: DB) -> AuthOut:
    """Mini app'ga kirish: Telegram ulangan o'quvchidan kod so'ralmaydi."""
    user = await db.scalar(select(User).where(User.telegram_chat_id == _telegram_id(body.init_data)))
    if user is None:
        raise NotFound("TELEGRAM_NOT_LINKED", "Bu Telegram hali akkauntga ulanmagan")
    if not user.is_active:
        raise Unauthorized("USER_BLOCKED", "Akkaunt bloklangan. Qo'llab-quvvatlash xizmatiga murojaat qiling")
    if user.role != Role.STUDENT:
        raise Forbidden("STUDENT_ONLY", "Bu bo'lim o'quvchilar uchun. O'qituvchilar Mentor AI ilovasidan foydalanadi")
    # Mini app har ochilganda yangi sessiya oladi (token saqlanmaydi) — eskisi yig'ilib qolmasin
    await db.execute(delete(AuthSession).where(AuthSession.user_id == user.id, AuthSession.device_name == DEVICE))
    pair = await sessions.open_session(db, user, DEVICE, client_ip(request))
    await db.commit()
    return AuthOut(tokens=TokensOut(**pair.__dict__), me=await me_out(db, user))


@router.post("/me/telegram/webapp", response_model=MeOut)
async def link_from_webapp(body: InitDataIn, student: CurrentStudent, db: DB) -> MeOut:
    """Mini app'da email kodi bilan kirgan o'quvchi: keyingi safar kodsiz kirishi uchun Telegram'ini ulaymiz."""
    await telegram.link_chat(db, student, _telegram_id(body.init_data))
    return await me_out(db, student)


@router.post("/me/telegram/link", response_model=TelegramLinkOut)
async def create_link(user: CurrentUser) -> TelegramLinkOut:
    if not telegram.enabled():
        raise AppError("TELEGRAM_NOT_CONFIGURED", "Telegram bot hali ulanmagan", 503)
    return TelegramLinkOut(url=telegram.link_url(user.id))


@router.delete("/me/telegram", response_model=MeOut)
async def unlink(user: CurrentUser, db: DB) -> MeOut:
    user.telegram_chat_id = None
    await db.commit()
    return await me_out(db, user)


@router.post("/telegram/webhook", include_in_schema=False)
async def webhook(
    payload: dict[str, Any], db: DB, x_telegram_bot_api_secret_token: Annotated[str, Header()] = ""
) -> dict:
    if not telegram.enabled() or not hmac.compare_digest(
        x_telegram_bot_api_secret_token.encode(), telegram.webhook_secret().encode()
    ):
        raise NotFound("NOT_FOUND", "Topilmadi")
    reply = await telegram.handle_update(db, payload)
    # Javobni alohida so'rovsiz, webhook javobining o'zida qaytaramiz
    return {"method": "sendMessage", "chat_id": payload["message"]["chat"]["id"], **reply} if reply else {}
