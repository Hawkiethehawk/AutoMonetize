"""Stateless FastAPI app factory for the AuMo v2 3+2 console."""

from __future__ import annotations

from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from aumo import __version__
from aumo.api.deps import ApiContext, require_api_token
from aumo.api.routes import accounts, monety, system, templates
from aumo.core.config import AumoSettings
from aumo.storage.db import Database


def create_app(settings: AumoSettings | None = None) -> FastAPI:
    """Create the minimalist 3+2 FastAPI app with embedded static SPA serving."""
    effective_settings = settings or AumoSettings()
    ext_cfg = effective_settings.load_external_config()
    db = Database(effective_settings.db_path)
    db.ensure_initialized()

    app = FastAPI(
        title="AuMo v2 Console API",
        version=__version__,
        docs_url="/api/docs",
        redoc_url=None,
    )
    app.state.ctx = ApiContext(settings=effective_settings, db=db, ext_cfg=ext_cfg)

    origins = [o.strip() for o in effective_settings.cors_origins.split(",") if o.strip()]
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    # Unauthenticated health probe for local & container readiness checks.
    app.include_router(system.health_router)

    # Protected 3+2 API routers (no creation wizard, task board, SSE, or Tools write forms).
    auth_deps = [Depends(require_api_token)]
    app.include_router(accounts.router, dependencies=auth_deps)
    app.include_router(templates.router, dependencies=auth_deps)
    app.include_router(monety.router, dependencies=auth_deps)
    app.include_router(system.router, dependencies=auth_deps)

    static_dir = Path(__file__).resolve().parent / "static"
    assets_dir = static_dir / "assets"
    if assets_dir.exists() and assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str) -> Response:
        if full_path.startswith("api/") or full_path == "api":
            return JSONResponse(status_code=404, content={"detail": "Not found"})
        if static_dir.exists():
            resolved_root = static_dir.resolve()
            if full_path:
                candidate = (resolved_root / full_path).resolve()
                if candidate.is_relative_to(resolved_root) and candidate.is_file():
                    return FileResponse(candidate)
            index_file = resolved_root / "index.html"
            if index_file.is_file():
                return FileResponse(index_file)
        return JSONResponse(
            status_code=200,
            content={
                "service": "AuMo v2 Console API",
                "version": __version__,
                "static_ui_ready": False,
                "hint": "Build webui/ into src/aumo/api/static/ to enable the embedded console.",
            },
        )

    return app
