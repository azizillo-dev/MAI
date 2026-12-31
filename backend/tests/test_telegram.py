"""Telegram bot: akkauntni ulash, webhook himoyasi va bildirishnomalar."""

from datetime import timedelta
import hashlib
import hmac
import json
import time
from urllib.parse import urlencode
import uuid

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.security import utcnow
from app.db import session as db_session
from app.models import Assignment, User
from app.services import jobs, telegram
from tests.test_assignments import _published, _setup, _submit

WEBHOOK = "/api/v1/telegram/webhook"


@pytest.fixture
def bot(monkeypatch):
    """Bot yoqilgan; Telegram'ga so'rov ketmaydi — yuborilganlar ro'yxatga tushadi."""
    s = get_settings()
    monkeypatch.setattr(s, "telegram_bot_token", "123:test")
    monkeypatch.setattr(s, "telegram_bot_username", "mentor_test_bot")
    sent: list[dict] = []

    async def fake_call(client, method, payload):
        sent.append({"method": method, **payload})
        return (403 if payload.get("chat_id") == 403 else 200), {}

    monkeypatch.setattr(telegram, "_call", fake_call)
    return sent


async def _say(client, chat_id: int, text: str, chat_type="private"):
    return await client.post(
        WEBHOOK, json={"update_id": 1, "message": {"chat": {"id": chat_id, "type": chat_type}, "text": text}},
        headers={"X-Telegram-Bot-Api-Secret-Token": telegram.webhook_secret()})


async def _token(client, h) -> str:
    r = await client.post("/api/v1/me/telegram/link", headers=h)
    assert r.status_code == 200, r.text
    url, _, token = r.json()["url"].partition("?start=")
    assert url == "https://t.me/mentor_test_bot" and len(token) <= 64
    return token


async def _link(client, h, chat_id: int):
    r = await _say(client, chat_id, f"/start {await _token(client, h)}")
    assert r.status_code == 200 and r.json()["text"] == telegram.LINKED


async def _linked(client, h) -> bool:
    return (await client.get("/api/v1/me", headers=h)).json()["telegram_linked"]


async def test_disabled_by_default(client):
    t, _, _ = await _setup(client, 0)
    assert (await client.get("/api/v1/me", headers=t)).json()["telegram_available"] is False
    assert (await client.post("/api/v1/me/telegram/link", headers=t)).status_code == 503
    assert (await client.post(WEBHOOK, json={})).status_code == 404


async def test_link_stop_and_unlink(client, bot):
    _, _, (s,) = await _setup(client, 1)
    assert not await _linked(client, s)
    await _link(client, s, 11)
    assert await _linked(client, s)
    assert (await _say(client, 11, "/stop")).json()["text"] == telegram.STOPPED
    assert not await _linked(client, s)
    assert (await _say(client, 11, "/start")).json()["text"] == telegram.RESUMED
    assert await _linked(client, s)
    r = await client.delete("/api/v1/me/telegram", headers=s)
    assert r.status_code == 200 and r.json()["telegram_linked"] is False


async def test_one_chat_belongs_to_one_account(client, bot):
    _, _, (s1, s2) = await _setup(client, 2)
    await _link(client, s1, 11)
    await _link(client, s2, 11)
    assert not await _linked(client, s1) and await _linked(client, s2)


async def test_bad_tokens_and_webhook_secret(client, bot, monkeypatch):
    _, _, (s,) = await _setup(client, 1)
    token = await _token(client, s)
    forged = ("B" if token[0] == "A" else "A") + token[1:]
    for bad in (forged, "salom", "!!!", "ўзбек", token[:-4]):
        assert (await _say(client, 11, f"/start {bad}")).json()["text"] == telegram.LINK_EXPIRED
    monkeypatch.setattr(telegram, "LINK_TTL_SECONDS", -1)
    assert (await _say(client, 11, f"/start {await _token(client, s)}")).json()["text"] == telegram.LINK_EXPIRED
    # Sirsiz yoki noto'g'ri sir bilan webhook ishlamaydi
    body = {"message": {"chat": {"id": 11, "type": "private"}, "text": f"/start {token}"}}
    assert (await client.post(WEBHOOK, json=body)).status_code == 404
    assert (await client.post(WEBHOOK, json=body, headers={"X-Telegram-Bot-Api-Secret-Token": "x"})).status_code == 404
    assert not await _linked(client, s)


async def test_help_and_ignored_updates(client, bot):
    assert (await _say(client, 11, "/start")).json()["text"] == telegram.HELP
    assert (await _say(client, 11, "salom")).json()["text"] == telegram.HELP
    assert (await _say(client, -5, "/start", chat_type="group")).json() == {}
    r = await client.post(WEBHOOK, json={"update_id": 1},
                          headers={"X-Telegram-Bot-Api-Secret-Token": telegram.webhook_secret()})
    assert r.status_code == 200 and r.json() == {}


async def test_student_gets_new_assignment_and_result_without_score(client, bot):
    t, g, (s, other) = await _setup(client, 2)
    await _link(client, s, 11)
    await _link(client, t, 99)
    a = await _published(client, t, g)
    await jobs.drain()
    assert [m["chat_id"] for m in bot] == [11] and "Yangi vazifa" in bot[0]["text"]

    bot.clear()
    await _submit(client, s, a)
    await jobs.drain()
    assert [m["chat_id"] for m in bot] == [11]
    assert "tekshirildi" in bot[0]["text"] and "8" not in bot[0]["text"]  # baho (8) yozilmaydi

    # Ustoz birinchi marta baholasa xabar boradi, keyingi tuzatishda — yo'q
    bot.clear()
    sub_id = (await client.get(f"/api/v1/assignments/{a['id']}/submissions", headers=t)).json()[0]["id"]
    for score in (3, 4):
        r = await client.post(f"/api/v1/submissions/{sub_id}/review", headers=t, json={"score": score})
        assert r.status_code == 200, r.text
        await jobs.drain()
    assert [m["chat_id"] for m in bot] == [11]


async def test_teacher_is_told_when_review_needed(client, bot, monkeypatch):
    t, g, (s,) = await _setup(client, 1)
    await _link(client, s, 11)
    await _link(client, t, 99)
    a = await _published(client, t, g)
    await jobs.drain()
    bot.clear()
    monkeypatch.setattr(get_settings(), "ai_min_confidence", 0.95)  # fake AI ishonchi 0.9
    await _submit(client, s, a)
    await jobs.drain()
    assert [m["chat_id"] for m in bot] == [99] and "kutmoqda" in bot[0]["text"]
    assert "Valiyev" not in bot[0]["text"]


async def test_due_reminder_once_and_only_to_those_who_did_not_submit(client, bot):
    t, g, (s1, s2) = await _setup(client, 2)
    await _link(client, s1, 11)
    await _link(client, s2, 22)
    a = await _published(client, t, g)
    await _submit(client, s1, a)
    await jobs.drain()
    bot.clear()
    await telegram.send_due_reminders()
    assert bot == []  # muddatgacha hali 24 soat

    async def shift(**kw):
        async with db_session.get_sessionmaker()() as db:
            row = await db.get(Assignment, uuid.UUID(a["id"]))
            for k, v in kw.items():
                setattr(row, k, v)
            await db.commit()

    await shift(due_at=utcnow() + timedelta(hours=2))
    await telegram.send_due_reminders()
    assert bot == []  # hozirgina nashr qilingan
    await shift(published_at=utcnow() - timedelta(hours=5))
    await telegram.send_due_reminders()
    await telegram.send_due_reminders()
    assert [m["chat_id"] for m in bot] == [22] and "Muddat yaqin" in bot[0]["text"]


async def test_blocked_bot_stops_messages(client, bot):
    t, g, (s,) = await _setup(client, 1)
    await _link(client, s, 403)
    await _published(client, t, g)
    await jobs.drain()
    assert not await _linked(client, s)
    async with db_session.get_sessionmaker()() as db:  # mini app'ga kirish saqlanadi
        assert await db.scalar(select(User.id).where(User.telegram_chat_id == 403))


async def test_webhook_registration_needs_https(client, bot, monkeypatch):
    await telegram.setup_webhook()
    assert bot == []
    monkeypatch.setattr(get_settings(), "public_api_url", "https://api.example.uz")
    await telegram.setup_webhook()
    assert bot[0]["method"] == "setWebhook" and bot[0]["url"] == "https://api.example.uz/api/v1/telegram/webhook"
    assert bot[1]["method"] == "setChatMenuButton"
    assert bot[1]["menu_button"]["web_app"]["url"] == "https://api.example.uz/tg/"


# ---------------------------------------------------------------- Mini app


def _init_data(user_id: int, token="123:test", age=0) -> str:
    fields = {"auth_date": str(int(time.time()) - age), "query_id": "AA", "signature": "x",
              "user": json.dumps({"id": user_id, "first_name": "Ali & Vali"})}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    return urlencode({**fields, "hash": hmac.new(key, check.encode(), hashlib.sha256).hexdigest()})


async def _sign_in(client, init_data: str):
    return await client.post("/api/v1/auth/telegram", json={"init_data": init_data})


async def test_webapp_sign_in_and_link(client, bot):
    _, _, (s,) = await _setup(client, 1)
    r = await _sign_in(client, _init_data(11))
    assert r.status_code == 404 and r.json()["error"]["code"] == "TELEGRAM_NOT_LINKED"
    # Email/SMS kodi bilan kirgan o'quvchi Telegram'ini ulaydi — keyin kodsiz kiradi
    r = await client.post("/api/v1/me/telegram/webapp", json={"init_data": _init_data(11)}, headers=s)
    assert r.status_code == 200 and r.json()["telegram_linked"]
    first = (await _sign_in(client, _init_data(11))).json()["tokens"]["access_token"]
    second = (await _sign_in(client, _init_data(11))).json()["tokens"]["access_token"]
    get = lambda t: client.get("/api/v1/student/assignments", headers={"Authorization": f"Bearer {t}"})
    assert (await get(second)).status_code == 200
    assert (await get(first)).status_code == 401  # mini app sessiyalari yig'ilib qolmaydi
    assert (await client.get("/api/v1/me", headers=s)).status_code == 200  # ilovadagi sessiya joyida
    # /stop faqat xabarlarni to'xtatadi
    await _say(client, 11, "/stop")
    assert (await _sign_in(client, _init_data(11))).status_code == 200


async def test_webapp_rejects_forged_or_old_data(client, bot):
    _, _, (s,) = await _setup(client, 1)
    await _link(client, s, 11)
    good = _init_data(11)
    for bad in (_init_data(11, token="999:other"), _init_data(11, age=90000), good.replace("%3A+11", "%3A+12"),
                "", "hash=", "user=1&hash=ў"):
        assert bad != good
        assert (await _sign_in(client, bad)).status_code == 401
        assert (await client.post("/api/v1/me/telegram/webapp", json={"init_data": bad}, headers=s)).status_code == 401


async def test_webapp_is_for_students_only(client, bot):
    t, _, _ = await _setup(client, 0)
    await _link(client, t, 99)
    r = await _sign_in(client, _init_data(99))
    assert r.status_code == 403 and r.json()["error"]["code"] == "STUDENT_ONLY"
    assert (await client.post("/api/v1/me/telegram/webapp", json={"init_data": _init_data(99)}, headers=t)).status_code == 403


async def test_group_invite_opens_webapp(client, bot, monkeypatch):
    monkeypatch.setattr(get_settings(), "public_api_url", "https://api.example.uz")
    t, g, _ = await _setup(client, 0)
    arg = (await client.get(f"/api/v1/groups/{g['id']}", headers=t)).json()["telegram_invite_url"].partition("?start=")[2]
    assert len(arg) <= 64
    r = (await _say(client, 11, f"/start {arg}")).json()
    url = r["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"]
    assert url == f"https://api.example.uz/tg/?join={arg[2:]}"
    code, _, token = arg[2:].partition("_")
    from tests.conftest import make_student
    s = await make_student(client)
    r = await client.post("/api/v1/memberships", json={"code": code, "invite_token": token}, headers=s)
    assert r.status_code == 201, r.text


async def test_webapp_files_are_served(client):
    r = await client.get("/tg/")
    assert r.status_code == 200 and "app.js" in r.text and "telegram.org" in r.headers["content-security-policy"]
    for path in ("app.js", "app.css", "katex/katex.min.js", "katex/katex.min.css"):
        assert (await client.get(f"/tg/{path}")).status_code == 200
