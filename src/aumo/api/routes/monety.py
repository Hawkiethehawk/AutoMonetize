"""Read-only monetization monitoring & change-attribution routes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status

from aumo.api.deps import ApiContext, get_ctx
from aumo.core.errors import ValidationBlockedError
from aumo.monety.monitor import MonetyService

router = APIRouter(prefix="/api/monety", tags=["monety"])


def _service(ctx: ApiContext) -> MonetyService:
    mc = ctx.ext_cfg.monety
    monitors_dir = Path(mc.monitors_dir) if mc.monitors_dir else None
    return MonetyService(
        Path(mc.analytics_db_path),
        monitors_dir=monitors_dir,
        default_adx_scope=mc.default_adx_scope,
    )


@router.get("/overview")
def overview(
    output_mode: str = Query(default="internal"),
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    try:
        return _service(ctx).portfolio_overview(output_mode=output_mode)
    except ValidationBlockedError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=exc.to_dict()) from exc


@router.get("/monitors")
def monitors(
    mediation: str | None = Query(default=None),
    output_mode: str = Query(default="internal"),
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    try:
        items = _service(ctx).list_monitors(mediation=mediation or None, output_mode=output_mode)
    except ValidationBlockedError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=exc.to_dict()) from exc
    return {"count": len(items), "monitors": items}


@router.get("/changes")
def changes(
    app: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    output_mode: str = Query(default="internal"),
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    try:
        batches = _service(ctx).ledger.list_batches(
            app_filter=app or None, limit=limit, output_mode=output_mode
        )
    except ValidationBlockedError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=exc.to_dict()) from exc
    return {"count": len(batches), "batches": batches}


@router.get("/changes/{batch_id}/items")
def change_items(
    batch_id: int,
    adx_scope: str = Query(default="include_all"),
    output_mode: str = Query(default="internal"),
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    try:
        items = _service(ctx).ledger.get_batch_items(
            batch_id, adx_scope=adx_scope, output_mode=output_mode
        )
    except ValidationBlockedError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=exc.to_dict()) from exc
    return {"batch_id": batch_id, "adx_scope": adx_scope, "count": len(items), "items": items}
