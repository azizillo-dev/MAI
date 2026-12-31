"""Telegram bot: bildirishnomalar (ilovada push yo'q — o'quvchi va ustoz xabarni shu yerdan oladi).

Ulash: ilova -> Sozlamalar -> "Telegram'ni ulash" -> t.me/<bot>?start=<token> -> foydalanuvchi START bosadi.
Token imzolangan va 10 daqiqa amal qiladi (bazada saqlanmaydi). Bot yangilanishlarni webhook orqali oladi:
server 2 jarayonda ishlaydi, getUpdates esa faqat bitta jarayonga ruxsat beradi.

Mini app (/tg, app/miniapp): o'quvchi vazifalarni Telegram ichida bajaradi. Telegram imzolagan `initData` bilan
kiradi; akkaunt ulanmagan bo'lsa avval email kodi bilan kirib, shu Telegram'ni ulaydi (ikkinchi akkaunt ochilmaydi).

Xabarlarda baho, izoh va o'quvchi ismi YOZILMAYDI — ular faqat ilovada ko'rinadi. To'lov haqida ham yozilmaydi.
"""

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import time
import uuid
from datetime import datetime, timedelta
from urllib.parse import parse_qsl

import httpx
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import as_utc, utcnow
from app.db.session import get_sessionmaker
from app.models import (
    Assignment,
    AssignmentStatus,
    Group,
    GroupMember,
    GroupStatus,
    MemberStatus,
    Role,
    Submission,
    SubmissionStatus,
    User,
)

log = logging.getLogger("telegram")
# httpx INFO darajada so'rov manzilini yozadi, Telegram manzilida esa bot tokeni bor
logging.getLogger("httpx").setLevel(logging.WARNING)

LINK_TTL_SECONDS = 600
# Mini app shuncha vaqt ochiq turishi mumkin: sessiya tugasa shu ma'lumot bilan qayta kiradi
INIT_DATA_TTL_SECONDS = 86400
_SIG_BYTES = 16
_INVITE = re.compile(r"g_([A-Za-z0-9]{4,20}_[A-Za-z0-9_-]{8,40})")

HELP = (
    "Men Mentor AI botiman: yangi vazifa, tekshirilgan ish va yaqinlashgan muddat haqida xabar beraman.\n\n"
    "O'quvchimisiz? Vazifalarni ilovasiz, shu yerning o'zida bajaring — «Vazifalar» tugmasini bosing.\n\n"
    "Mentor AI ilovasidagi akkauntni ulash uchun: ilovada Sozlamalar → Bildirishnomalar → «Telegram'ni ulash» tugmasini bosing.\n"
    "To'xtatish: /stop"
)
LINKED = "✅ Ulandi! Endi muhim xabarlar shu yerga keladi.\n\nTo'xtatish: /stop"
LINK_EXPIRED = "Havola eskirgan. Ilovada «Telegram'ni ulash» tugmasini qayta bosing."
STOPPED = "Xabarlar to'xtatildi. Qayta yoqish: /start"
RESUMED = "🔔 Xabarlar yoqilgan. To'xtatish: /stop"
INVITED = "Ustozingiz sizni guruhga taklif qildi. Qo'shilish uchun tugmani bosing 👇"


def enabled() -> bool:
    s = get_settings()
    return bool(s.telegram_bot_token and s.telegram_bot_username)


# ---------------------------------------------------------------- Akkauntni ulash


def _sign(purpose: str, data: bytes) -> bytes:
    return hmac.new(get_settings().jwt_secret.encode(), purpose.encode() + b":" + data, hashlib.sha256).digest()


def webhook_secret() -> str:
    return _sign("telegram-webhook", get_settings().telegram_bot_token.encode()).hex()


def link_url(user_id: uuid.UUID) -> str:
    # start parametri ko'pi bilan 64 belgi — JWT sig'maydi: 16 (id) + 4 (muddat) + 16 (imzo) bayt = 48 belgi
    data = user_id.bytes + int(time.time() + LINK_TTL_SECONDS).to_bytes(4, "big")
    token = base64.urlsafe_b64encode(data + _sign("telegram-link", data)[:_SIG_BYTES]).decode()
    return f"https://t.me/{get_settings().telegram_bot_username.lstrip('@')}?start={token}"


def invite_url(code: str, token: str) -> str:
    """Guruhga taklif: bot START'dan keyin mini app'ni shu guruh bilan ochadigan tugma beradi."""
    return f"https://t.me/{get_settings().telegram_bot_username.lstrip('@')}?start=g_{code}_{token}"


def webapp_url(query: str = "") -> str | None:
    base = get_settings().public_api_url.rstrip("/")
    return f"{base}/tg/{query}" if base.startswith("https://") else None  # Telegram faqat https'ni ochadi


def _button(text: str, query: str = "") -> dict:
    url = webapp_url(query)
    return {"reply_markup": {"inline_keyboard": [[{"text": text, "web_app": {"url": url}}]]}} if url else {}


def read_init_data(init_data: str) -> int | None:
    """Mini app yuborgan `initData` imzosini tekshiradi va Telegram foydalanuvchi ID'sini qaytaradi.

    Shaxsiy suhbatda chat ID == foydalanuvchi ID, shuning uchun u `telegram_chat_id` bilan solishtiriladi.
    """
    fields = dict(parse_qsl(init_data, keep_blank_values=True))
    received = fields.pop("hash", "")
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    key = hmac.new(b"WebAppData", get_settings().telegram_bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(key, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(received.encode(), expected.encode()):
        return None
    try:
        if time.time() - int(fields["auth_date"]) > INIT_DATA_TTL_SECONDS:
            return None
        return int(json.loads(fields["user"])["id"])
    except (KeyError, ValueError, TypeError):
        return None


def _read_link_token(token: str) -> uuid.UUID | None:
    try:
        raw = base64.urlsafe_b64decode(token)
    except ValueError:
        return None
    data, sig = raw[:20], raw[20:]
    if len(raw) != 20 + _SIG_BYTES or not hmac.compare_digest(sig, _sign("telegram-link", data)[:_SIG_BYTES]):
        return None
    if int.from_bytes(data[16:], "big") < time.time():
        return None
    return uuid.UUID(bytes=data[:16])


async def link_chat(db: AsyncSession, user: User, chat_id: int) -> None:
    """Bitta Telegram — bitta akkaunt: boshqasiga ulangan bo'lsa, o'shandan uziladi."""
    await db.execute(
        update(User).where(User.telegram_chat_id == chat_id, User.id != user.id).values(telegram_chat_id=None)
    )
    user.telegram_chat_id = chat_id
    user.telegram_notify = True
    await db.commit()


async def _set_notify(db: AsyncSession, chat_id: int, on: bool) -> bool:
    """Xabarlarni yoqadi/o'chiradi. Shu suhbatga akkaunt ulanmagan bo'lsa False."""
    row = (await db.execute(
        update(User).where(User.telegram_chat_id == chat_id).values(telegram_notify=on).returning(User.id)
    )).first()
    await db.commit()
    return row is not None


async def handle_update(db: AsyncSession, payload: dict) -> dict | None:
    """Kelgan xabarga javob: matn va tugma (None — javob berilmaydi). Faqat shaxsiy suhbat: guruhda bot jim turadi."""
    message = payload.get("message") or {}
    chat = message.get("chat") or {}
    if chat.get("type") != "private" or not isinstance(chat.get("id"), int):
        return None
    command, _, arg = (message.get("text") or "").strip().partition(" ")
    arg = arg.strip()
    if command == "/stop":
        await _set_notify(db, chat["id"], False)
        return {"text": STOPPED}
    if command != "/start":
        return {"text": HELP, **_button("Vazifalar")}
    if not arg:
        return {"text": RESUMED if await _set_notify(db, chat["id"], True) else HELP, **_button("Vazifalar")}
    if invite := _INVITE.fullmatch(arg):
        return {"text": INVITED, **_button("Guruhga qo'shilish", f"?join={invite[1]}")}
    user_id = _read_link_token(arg)
    user = await db.get(User, user_id) if user_id else None
    if user is None or not user.is_active:
        return {"text": LINK_EXPIRED}
    await link_chat(db, user, chat["id"])
    return {"text": LINKED, **(_button("Vazifalar") if user.role == Role.STUDENT else {})}


# ---------------------------------------------------------------- Yuborish


async def _call(client: httpx.AsyncClient, method: str, payload: dict) -> tuple[int, dict]:
    """(HTTP holati, javob). Tarmoq xatosida (0, {}). Xato matnini yozmaymiz — unda token bo'lishi mumkin."""
    url = f"https://api.telegram.org/bot{get_settings().telegram_bot_token}/{method}"
    try:
        r = await client.post(url, json=payload)
        return r.status_code, r.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("Telegram %s: %s", method, type(exc).__name__)
        return 0, {}


async def _send(chat_ids: list[int], text: str, extra: dict | None = None) -> None:
    if not chat_ids:
        return
    from app.services.assignments import TASHKENT  # aylanma import bo'lmasin

    hour = utcnow().astimezone(TASHKENT).hour
    silent = hour >= 22 or hour < 7  # kechasi ovozsiz
    blocked: list[int] = []
    async with httpx.AsyncClient(timeout=15) as client:
        for chat_id in chat_ids:
            for _ in range(3):
                status, body = await _call(client, "sendMessage", {
                    "chat_id": chat_id, "text": text, "disable_notification": silent, **(extra or {})})
                if status != 429:
                    break
                await asyncio.sleep(min(60, (body.get("parameters") or {}).get("retry_after", 1)))
            if status == 403:  # foydalanuvchi botni bloklagan
                blocked.append(chat_id)
            elif status != 200:
                log.warning("Telegram xabari yuborilmadi (%s)", status)
            await asyncio.sleep(0.05)  # Telegram limiti: soniyasiga ~30 xabar
    if blocked:
        async with get_sessionmaker()() as db:
            for chat_id in blocked:
                await _set_notify(db, chat_id, False)


async def setup_webhook() -> None:
    """Server ishga tushganda webhook'ni ro'yxatdan o'tkazadi (qayta chaqirish zararsiz)."""
    base = get_settings().public_api_url.rstrip("/")
    if not base.startswith("https://"):
        log.warning("PUBLIC_API_URL https emas — Telegram webhook o'rnatilmadi")
        return
    async with httpx.AsyncClient(timeout=15) as client:
        status, body = await _call(client, "setWebhook", {
            "url": f"{base}/api/v1/telegram/webhook",
            "secret_token": webhook_secret(),
            "allowed_updates": ["message"],
        })
        # Suhbat pastidagi doimiy "Vazifalar" tugmasi mini app'ni ochadi
        await _call(client, "setChatMenuButton", {
            "menu_button": {"type": "web_app", "text": "Vazifalar", "web_app": {"url": webapp_url()}}})
    if status == 200:
        log.info("Telegram webhook tayyor")
    else:
        log.error("Telegram webhook o'rnatilmadi (%s): %s", status, body.get("description"))


# ---------------------------------------------------------------- Bildirishnomalar


def _due(value: datetime) -> str:
    from app.services.assignments import TASHKENT

    return as_utc(value).astimezone(TASHKENT).strftime("%d.%m, %H:%M")


def _group_chats(group_id: uuid.UUID):
    return (
        select(User.telegram_chat_id)
        .join(GroupMember, GroupMember.student_id == User.id)
        .where(
            GroupMember.group_id == group_id,
            GroupMember.status == MemberStatus.ACTIVE,
            User.is_active,
            User.telegram_chat_id.is_not(None),
            User.telegram_notify,
        )
    )


async def notify_new_assignment(assignment_id: uuid.UUID) -> None:
    async with get_sessionmaker()() as db:
        a = await db.get(Assignment, assignment_id)
        if a is None:
            return
        text = f"📚 Yangi vazifa: {a.title}\nGuruh: {a.group.name}\nMuddat: {_due(a.due_at)}"
        chats = list(await db.scalars(_group_chats(a.group_id)))
    await _send(chats, text, _button("Vazifani ochish", f"?a={assignment_id}"))


async def notify_submission(submission_id: uuid.UUID) -> None:
    """Natija tayyor bo'lsa — o'quvchiga, qo'lda ko'rish kerak bo'lsa — ustozga."""
    async with get_sessionmaker()() as db:
        sub = await db.get(Submission, submission_id)
        if sub is None:
            return
        a = sub.assignment
        extra = None
        if sub.status == SubmissionStatus.GRADED:
            user = sub.student
            text = f"✅ Ishingiz tekshirildi: {a.title}"
            extra = _button("Natijani ko'rish", f"?a={a.id}")
        elif sub.status in (SubmissionStatus.NEEDS_REVIEW, SubmissionStatus.FAILED):
            user = await db.get(User, a.teacher_id)
            text = f"👀 Bitta ish sizning tekshiruvingizni kutmoqda: {a.title}\nGuruh: {a.group.name}"
        else:
            return
    if user and user.is_active and user.telegram_chat_id and user.telegram_notify:
        await _send([user.telegram_chat_id], text, extra)


async def send_due_reminders() -> None:
    """Muddat yaqin va hali topshirmaganlarga eslatma. Har vazifa uchun bir marta."""
    now = utcnow()
    async with get_sessionmaker()() as db:
        # Belgilash va tanlash bitta so'rovda: ikki jarayon bir vazifani ikki marta eslatmaydi.
        # Yaqinda nashr qilingan vazifaga eslatma "yangi vazifa" xabari ketidan darhol bormasin
        ids = list(await db.scalars(
            update(Assignment)
            .where(
                Assignment.status == AssignmentStatus.PUBLISHED,
                Assignment.due_reminded_at.is_(None),
                Assignment.due_at > now,
                Assignment.due_at <= now + timedelta(hours=get_settings().telegram_reminder_hours),
                Assignment.published_at <= now - timedelta(hours=1),
                Assignment.group_id.in_(select(Group.id).where(Group.status == GroupStatus.ACTIVE)),
            )
            .values(due_reminded_at=now)
            .returning(Assignment.id)
            .execution_options(synchronize_session=False)
        ))
        await db.commit()
        outbox = []
        for a in [await db.get(Assignment, i) for i in ids]:
            done = select(Submission.student_id).where(Submission.assignment_id == a.id)
            chats = list(await db.scalars(_group_chats(a.group_id).where(User.id.not_in(done))))
            outbox.append((chats, f"⏰ Muddat yaqin: {a.title}\nTopshirish: {_due(a.due_at)} gacha",
                           _button("Topshirish", f"?a={a.id}")))
    for chats, text, extra in outbox:
        await _send(chats, text, extra)
