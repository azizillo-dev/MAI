import logging
from contextlib import asynccontextmanager
from html import escape

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import admin, assignments, auth, chat, extras, gamification, groups, me, teachers, telegram as telegram_routes
from app.core.config import get_settings
from app.core.errors import register_error_handlers
from app.db.session import get_sessionmaker
from app.services import jobs, telegram
from app.services.assignments import resume_pending
from app.services.jetons import seed_jetons
from app.services.plans import seed_plans

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(_: FastAPI):
    async with get_sessionmaker()() as db:
        await seed_plans(db)
        await seed_jetons(db)
    await resume_pending()
    # Har daqiqada: jarayon yiqilib qolgan (ijarasi tugagan) AI ishlarini qayta navbatga qo'yadi
    sweeper = jobs.start_periodic(get_settings().ai_sweep_seconds, resume_pending)
    periodic = [sweeper]
    if telegram.enabled():
        jobs.spawn_light(telegram.setup_webhook)
        periodic.append(jobs.start_periodic(300, telegram.send_due_reminders))
    yield
    for task in periodic:
        task.cancel()


LEGAL_UPDATED = "2026-yil 31-dekabr"
_LEGAL_TITLES = {"privacy": "Maxfiylik siyosati", "terms": "Foydalanish shartlari", "delete-account": "Akkauntni o‘chirish"}


def _legal_pages(support_email: str) -> dict[str, str]:
    folder = Path(__file__).parent / "legal"
    base = (folder / "_base.html").read_text(encoding="utf-8")
    support = (
        f'<a href="mailto:{escape(support_email)}">{escape(support_email)}</a> yoki ilovadagi «Yordam va taklif» bo‘limi'
        if support_email
        else "ilovadagi <strong>Sozlamalar → Yordam va taklif</strong> bo‘limi"
    )
    pages = {}
    for slug, title in _LEGAL_TITLES.items():
        content = (folder / f"{slug}.html").read_text(encoding="utf-8")
        content = content.replace("{{SUPPORT}}", support).replace("{{UPDATED}}", LEGAL_UPDATED)
        pages[slug] = base.replace("{{TITLE}}", title).replace("{{CONTENT}}", content)
    return pages


class MiniAppFiles(StaticFiles):
    """Mini app fayllari: har safar yangiligi tekshiriladi (ETag), faqat Telegram ichida ko'rsatiladi."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' https://telegram.org; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' https: data: blob:; frame-ancestors 'self' https://web.telegram.org"
        )
        return response


def _html_page(html: str):
    async def page() -> HTMLResponse:
        return HTMLResponse(html, headers={"Cache-Control": "public, max-age=600"})

    return page


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Mentor AI API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None,
    )
    register_error_handlers(app)
    for module in (auth, me, teachers, groups, gamification, extras, chat, telegram_routes, admin):
        app.include_router(module.router, prefix="/api/v1")
    # /api/v1/... va /media/... yo'llari routerning o'zida
    app.include_router(assignments.router)

    admin_html = (Path(__file__).parent / "admin_web" / "index.html").read_text(encoding="utf-8")

    @app.get("/admin", include_in_schema=False)
    async def admin_panel() -> HTMLResponse:
        return HTMLResponse(admin_html, headers={"Cache-Control": "no-store"})

    # Huquqiy sahifalar (Google Play listingi va ilova shu havolalarni ko'rsatadi)
    legal_pages = _legal_pages(settings.support_email)
    for slug, html in legal_pages.items():
        app.add_api_route(f"/{slug}", _html_page(html), methods=["GET"], include_in_schema=False)

    @app.get("/health", include_in_schema=False)
    async def health() -> dict:
        return {"ok": True}

    # Telegram mini app (o'quvchi uchun)
    app.mount("/tg", MiniAppFiles(directory=Path(__file__).parent / "miniapp", html=True), name="miniapp")

    # Oxirida: boshqa yo'llarga to'g'ri kelmagan so'rovlar sayt fayllariga tushadi
    if settings.site_dir:
        app.mount("/", StaticFiles(directory=settings.site_dir, html=True), name="site")

    return app


app = create_app()
