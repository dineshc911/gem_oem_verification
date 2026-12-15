"""GeM OEM Verification backend. Run: uvicorn backend.app.main:app --port 8000"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .api import applications, decisions, evidence, health, manual_review, reports, ui, verification, verification_routes
from .config import Settings, get_settings
from .dependencies import build_container
from .utils.exceptions import AppError
from .utils.logger import get_logger


def create_app(settings: Settings | None = None) -> FastAPI:
    s = settings or get_settings()
    log = get_logger("gem", s.log_level)

    mcp_app = mcp_ctx = None
    if s.embed_mcp:  # the research MCP server runs inside this process; the mcp_server package itself has no backend imports
        from .mcp_server.config import McpSettings
        from .mcp_server.context import Ctx
        from .mcp_server.server import create_server
        mcp_ctx = Ctx(McpSettings(_env_file=None, tavily_api_key=s.tavily_api_key, exa_api_key=s.exa_api_key, gleif_base_url=s.gleif_base_url,
                                  data_dir=s.data_dir, search_cache_enabled=s.search_cache_enabled, search_cache_ttl_seconds=s.search_cache_ttl_seconds,
                                  max_search_calls_per_application=s.max_search_calls_per_application, max_search_results=s.max_search_results,
                                  max_provider_concurrency=s.max_provider_concurrency, tavily_monthly_credit_budget=s.tavily_monthly_credit_budget,
                                  exa_monthly_budget=s.exa_monthly_budget, http_timeout_seconds=s.http_timeout_seconds, max_retries=s.max_retries,
                                  probe42_api_key=s.probe42_api_key, probe42_base_url=s.probe42_base_url,
                                  probe42_base_details_path=s.probe42_base_details_path,
                                  probe42_comprehensive_details_path=s.probe42_comprehensive_details_path,
                                  probe42_api_key_header=s.probe42_api_key_header, probe42_api_version=s.probe42_api_version,
                                  rdap_base_url=s.rdap_base_url, gdelt_base_url=s.gdelt_base_url))
        mcp_server = create_server(mcp_ctx)
        from .api.frontend_gateway import register  # tools the prototype frontend calls; agents never see them (tool filter)
        register(mcp_server, lambda: app.state.container)
        mcp_app = mcp_server.http_app(path="/mcp")
        from .agents.mcp_client import set_embedded
        set_embedded(mcp_app, mcp_server)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.container = build_container(s)
        app.state.mcp_embedded = bool(mcp_app)
        log.info("backend started", extra={"ctx": {"mode": s.execution_mode, "mcp": "embedded at /mcp" if mcp_app else s.mcp_server_url}})
        if mcp_app:
            async with mcp_app.lifespan(app):
                yield
        else:
            yield
        # shutdown: cancel in-flight runs and close MCP toolsets / sessions
        for t in list(app.state.container.executor._tasks.values()):
            t.cancel()
        try:
            from .agents.mcp_client import close_all
            await close_all()
        except Exception:  # noqa: BLE001
            pass
        if mcp_ctx:
            await mcp_ctx.aclose()

    app = FastAPI(title="GeM OEM Verification API", version="0.1.0", lifespan=lifespan,
                  description="AI-assisted OEM/reseller verification. Recommendations only; a human officer decides. POC - not production-security compliant.")
    app.add_middleware(CORSMiddleware, allow_origins=s.origins, allow_credentials=False,
                       allow_methods=["GET", "POST"], allow_headers=["Content-Type", "X-Officer-Id", "X-Officer-Token", "Idempotency-Key", "Last-Event-ID"])
    for r in (health.router, applications.router, verification.router, verification_routes.router, evidence.router, manual_review.router, decisions.router, reports.router,
              ui.router):
        app.include_router(r)

    if (ui.DIST / "assets").is_dir():  # JS/CSS of the built frontend (index.html is served by the /ui route)
        app.mount("/ui/assets", StaticFiles(directory=ui.DIST / "assets"), name="ui-assets")

    from fastapi.responses import RedirectResponse

    @app.get("/", include_in_schema=False)
    def home():  # the site's front page is the verification UI
        return RedirectResponse("/ui")

    if mcp_app:
        app.mount("/", mcp_app)  # after the API routers, so /api/* wins; serves /mcp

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
