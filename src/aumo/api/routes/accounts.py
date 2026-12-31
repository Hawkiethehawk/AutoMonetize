"""Accounts, encrypted secrets metadata, Tools session card, and category profiles routes."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from aumo.api.deps import ApiContext, get_ctx
from aumo.storage.repositories import AccountRepo, AuditRepo, ProfileRepo

router = APIRouter(tags=["accounts"])


class AccountUpsertBody(BaseModel):
    platform: str = Field(min_length=1)
    label: str = Field(min_length=1)
    role: str = "both"
    external_account_id: str = ""
    auth_mode: str = "api"
    status: str = "active"
    metadata: dict[str, Any] = Field(default_factory=dict)


class SecretUpsertBody(BaseModel):
    secret_kind: str = Field(min_length=1)
    payload: dict[str, Any]


class ProfileUpsertBody(BaseModel):
    slug: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    category: str = Field(min_length=1)
    default_mediation: str = Field(min_length=1)
    description: str = ""
    is_default: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)
    bindings: dict[str, int] = Field(default_factory=dict)


@router.get("/api/accounts")
def list_accounts(
    platform: str | None = Query(default=None),
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    accounts = AccountRepo.list_accounts_metadata(ctx.db, platform=platform or None)
    return {"count": len(accounts), "accounts": accounts}


@router.post("/api/accounts", status_code=status.HTTP_201_CREATED)
def upsert_account(
    body: AccountUpsertBody,
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    # Use a minimal write helper without touching secrets keyring when only updating metadata.
    with ctx.db.transaction() as conn:
        now = datetime.now(UTC).isoformat()
        existing = conn.execute(
            "SELECT id FROM accounts WHERE platform = ? AND label = ?;",
            (body.platform, body.label),
        ).fetchone()
        if existing is None:
            import json

            cur = conn.execute(
                """
                INSERT INTO accounts
                    (platform, role, label, external_account_id, auth_mode, status, revision, metadata_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?);
                """,
                (
                    body.platform,
                    body.role,
                    body.label,
                    body.external_account_id,
                    body.auth_mode,
                    body.status,
                    json.dumps(body.metadata, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            account_id = int(cur.lastrowid or 0)
        else:
            import json

            account_id = int(existing["id"])
            conn.execute(
                """
                UPDATE accounts
                SET role = ?, external_account_id = ?, auth_mode = ?, status = ?,
                    revision = revision + 1, metadata_json = ?, updated_at = ?
                WHERE id = ?;
                """,
                (
                    body.role,
                    body.external_account_id,
                    body.auth_mode,
                    body.status,
                    json.dumps(body.metadata, ensure_ascii=False),
                    now,
                    account_id,
                ),
            )
    AuditRepo(ctx.db).record(
        action="account.upsert",
        target_type="account",
        target_id=str(account_id),
        status="ok",
        actor="webui",
        detail={"platform": body.platform, "label": body.label, "auth_mode": body.auth_mode},
    )
    items = [a for a in AccountRepo.list_accounts_metadata(ctx.db) if int(a["id"]) == account_id]
    return {"account": items[0] if items else {}}


@router.put("/api/accounts/{account_id}/secret")
def put_account_secret(
    account_id: int,
    body: SecretUpsertBody,
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    existing = [a for a in AccountRepo.list_accounts_metadata(ctx.db) if int(a["id"]) == account_id]
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Account {account_id} not found")
    repo = AccountRepo(ctx.db, ctx.get_secrets())
    meta = repo.put_secret(account_id, body.secret_kind, body.payload)
    AuditRepo(ctx.db).record(
        action="account.secret.upsert",
        target_type="account",
        target_id=str(account_id),
        status="ok",
        actor="webui",
        detail={"secret_kind": body.secret_kind, "revision": meta["revision"]},
    )
    return {
        "account_id": meta["account_id"],
        "secret_kind": meta["secret_kind"],
        "key_version": meta["key_version"],
        "revision": meta["revision"],
        "updated_at": meta["updated_at"],
    }


@router.delete("/api/accounts/{account_id}")
def delete_account(
    account_id: int,
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    with ctx.db.transaction() as conn:
        cur = conn.execute("DELETE FROM accounts WHERE id = ?;", (account_id,))
    if cur.rowcount == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Account {account_id} not found")
    AuditRepo(ctx.db).record(
        action="account.delete",
        target_type="account",
        target_id=str(account_id),
        status="ok",
        actor="webui",
    )
    return {"deleted": True, "account_id": account_id}


@router.get("/api/accounts/tools-session")
def tools_session_status(ctx: ApiContext = Depends(get_ctx)) -> dict[str, Any]:
    te = ctx.ext_cfg.tools_engine
    session_path = Path(te.session_file)
    exists = session_path.exists()
    updated_at: str | None = None
    if exists:
        mtime = session_path.stat().st_mtime
        updated_at = datetime.fromtimestamp(mtime, tz=UTC).isoformat()
    return {
        "api_base_url_configured": bool(te.api_base_url.strip()),
        "config_base_url_configured": bool(te.config_base_url.strip()),
        "verify_base_url_configured": bool(te.verify_base_url.strip()),
        "session_file": te.session_file,
        "session_exists": exists,
        "session_updated_at": updated_at,
        "note": (
            "Encrypted Tools Engine session file found."
            if exists
            else "No Tools Engine session file yet; authenticate via Feishu QR scan when required."
        ),
    }


@router.get("/api/profiles")
def list_profiles(
    category: str | None = Query(default=None),
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    profiles = ProfileRepo(ctx.db).list_profiles(category=category or None)
    return {"count": len(profiles), "profiles": profiles}


@router.post("/api/profiles", status_code=status.HTTP_201_CREATED)
def upsert_profile(
    body: ProfileUpsertBody,
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    repo = ProfileRepo(ctx.db)
    profile = repo.upsert_profile(
        slug=body.slug,
        display_name=body.display_name,
        category=body.category,
        default_mediation=body.default_mediation,
        description=body.description,
        is_default=body.is_default,
        metadata=body.metadata,
    )
    pid = int(profile["id"])
    valid_ids = {int(a["id"]) for a in AccountRepo.list_accounts_metadata(ctx.db)}
    for platform, account_id in body.bindings.items():
        if account_id not in valid_ids:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Binding platform {platform!r} references unknown account_id={account_id}",
            )
        repo.bind_platform(pid, platform, account_id)
    AuditRepo(ctx.db).record(
        action="profile.upsert",
        target_type="profile",
        target_id=body.slug,
        status="ok",
        actor="webui",
        detail={"category": body.category, "bindings_count": len(body.bindings)},
    )
    return {"profile": repo.get_profile(body.slug) or profile}


@router.delete("/api/profiles/{slug}")
def delete_profile(
    slug: str,
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    deleted = ProfileRepo(ctx.db).delete_profile(slug)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Profile {slug!r} not found")
    AuditRepo(ctx.db).record(
        action="profile.delete",
        target_type="profile",
        target_id=slug,
        status="ok",
        actor="webui",
    )
    return {"deleted": True, "slug": slug}
