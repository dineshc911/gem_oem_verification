"""GeM OEM Verification backend. Run: uvicorn backend.app.main:app --port 8000"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .api import applications, decisions, evidence, health, manual_review, reports, ui, verification, verification_routes
from .config import Settings, get_settings
from .dependencies import api_key, build_container
from .utils.exceptions import AppError
from .utils.logger import get_logger


def create_app(settings: Settings | None = None) -> FastAPI:
    s = settings or get_settings()
    log = get_logger("gem", s.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.container = build_container(s)
        log.info("backend started", extra={"ctx": {"mode": s.execution_mode, "research": s.claude_research_model}})
        if not s.app_api_key:
            log.warning("APP_API_KEY is not set: the API is open to anyone who can reach it (set it before deploying)")
        yield
        for t in list(app.state.container.executor._tasks.values()):  # shutdown: cancel in-flight runs
            t.cancel()

    app = FastAPI(title="GeM OEM Verification API", version="0.1.0", lifespan=lifespan,
                  description="AI-assisted OEM/reseller verification. Recommendations only; a human officer decides. POC - not production-security compliant.")
    app.add_middleware(CORSMiddleware, allow_origins=s.origins, allow_credentials=False,
                       allow_methods=["GET", "POST"], allow_headers=["Content-Type", "X-API-Key", "X-Officer-Id", "X-Officer-Token", "Idempotency-Key", "Last-Event-ID"])
    app.include_router(health.router)  # open: health checks
    for r in (applications.router, verification.router, verification_routes.router, evidence.router, manual_review.router, decisions.router, reports.router):
        app.include_router(r, dependencies=[Depends(api_key)])  # every other endpoint needs X-API-Key (when APP_API_KEY is set)
    app.include_router(ui.router)  # the /ui page is open; its API routes declare the key themselves

    if (ui.DIST / "assets").is_dir():  # JS/CSS of the built frontend (index.html is served by the /ui route)
        app.mount("/ui/assets", StaticFiles(directory=ui.DIST / "assets"), name="ui-assets")

    from fastapi.responses import RedirectResponse

    @app.get("/", include_in_schema=False)
    def home():  # the site's front page is the verification UI
        return RedirectResponse("/ui")

    @app.exception_handler(AppError)
    async def app_error(_: Request, exc: AppError):
        return JSONResponse({"error": {"code": exc.code, "message": exc.message}}, status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError):
        return JSONResponse({"error": {"code": "validation_error", "message": "Request validation failed",
                                       "details": [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]}}, status_code=422)

    @app.exception_handler(Exception)
    async def unhandled(_: Request, exc: Exception):
        log.exception("unhandled error")
        return JSONResponse({"error": {"code": "internal_error", "message": "Internal server error"}}, status_code=500)

    return app


app = create_app()
