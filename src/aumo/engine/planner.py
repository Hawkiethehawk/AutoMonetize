"""Risk-tiered execution planner (D11: single Gate 0 for create; Diff for modify/delete)."""

from __future__ import annotations

import json
import uuid
from typing import Any

from aumo.core.config import ExternalYamlConfig
from aumo.core.errors import ValidationBlockedError
from aumo.storage.db import Database, utc_now_iso
from aumo.storage.repositories import ProfileRepo, RunRepo
from aumo.templates.composer import diff_specs


class ExecutionPlanner:
    """Builds persisted plans keyed by a single `plan_id` (replaces 9 redundant hashes)."""

    def __init__(self, db: Database, config: ExternalYamlConfig) -> None:
        self._db = db
        self._config = config
        self._run_repo = RunRepo(db)
        self._profile_repo = ProfileRepo(db)

    def resolve_profile_slug(
        self,
        *,
        category: str,
        max_account_hint: str = "",
        explicit_profile: str = "",
    ) -> str:
        """Resolve multi-entity account profile: explicit > Feishu hint > configured default."""
        if explicit_profile.strip():
            return explicit_profile.strip()
        profiles = self._profile_repo.list_profiles(category=category)
        if max_account_hint.strip():
            hint = max_account_hint.strip().lower()
            for prof in profiles:
                max_bind = (prof.get("bindings") or {}).get("max") or {}
                label = str(max_bind.get("account_label") or "").lower()
                if hint in label or hint in str(prof.get("slug") or "").lower():
                    return str(prof["slug"])
        if category == "regular_game" and self._config.default_regular_game_profile:
            return self._config.default_regular_game_profile
        for prof in profiles:
            if prof.get("is_default"):
                return str(prof["slug"])
        return str(profiles[0]["slug"]) if profiles else ""

    def create_plan(
        self,
        *,
        mode: str,
        apps: list[dict[str, Any]],
        bundle_key: str = "",
        mediation_platforms: list[str] | None = None,
        networks: list[str] | None = None,
        layers: list[str] | None = None,
        before_spec: dict[str, Any] | None = None,
        after_spec: dict[str, Any] | None = None,
        explicit_profile: str = "",
    ) -> dict[str, Any]:
        if mode not in ("create", "modify", "delete", "migrate"):
            raise ValidationBlockedError(f"Unsupported plan mode: {mode!r}")
        if not apps:
            raise ValidationBlockedError("Execution plan requires at least 1 app")

        plan_id = f"plan-{uuid.uuid4().hex[:12]}"
        selected_layers = layers or ["l1", "l2", "tools", "l3"]
        meds = mediation_platforms or []
        nets = networks or []

        resolved_apps: list[dict[str, Any]] = []
        for a in apps:
            cat = str(a.get("category") or "regular_game")
            slug = self.resolve_profile_slug(
                category=cat,
                max_account_hint=str(a.get("max_account_hint") or ""),
                explicit_profile=explicit_profile,
            )
            resolved_apps.append({**a, "resolved_profile": slug})

        diff_entries: list[dict[str, Any]] = []
        if mode in ("modify", "delete"):
            diff_entries = diff_specs(before_spec or {}, after_spec or {})

        request = {
            "mode": mode,
            "bundle_key": bundle_key,
            "apps": resolved_apps,
            "mediation_platforms": meds,
            "networks": nets,
            "layers": selected_layers,
            "requires_diff_confirmation": mode in ("modify", "delete"),
            "diff": diff_entries,
        }
        self._run_repo.create_run(plan_id=plan_id, mode=mode, request=request, status="planned")

        for a in resolved_apps:
            pkg = str(a.get("package_name") or "")
            if "l1" in selected_layers:
                for p in meds + nets:
                    self._run_repo.upsert_step(plan_id=plan_id, app_package=pkg, layer="l1", platform=p)
            if "l2" in selected_layers:
                for p in meds:
                    self._run_repo.upsert_step(plan_id=plan_id, app_package=pkg, layer="l2", platform=p)
            if "tools" in selected_layers:
                self._run_repo.upsert_step(
                    plan_id=plan_id, app_package=pkg, layer="tools", platform="tools_engine"
                )
            if "l3" in selected_layers:
                for p in nets + meds:
                    self._run_repo.upsert_step(plan_id=plan_id, app_package=pkg, layer="l3", platform=p)

        return {
            "plan_id": plan_id,
            "mode": mode,
            "gate": "diff_confirmation" if mode in ("modify", "delete") else "gate_0_single_confirm",
            "apps": resolved_apps,
            "layers": selected_layers,
            "mediation_platforms": meds,
            "networks": nets,
            "diff": diff_entries,
        }

    def confirm_plan(self, plan_id: str) -> dict[str, Any]:
        """Single Gate 0 (or Diff) confirmation unlocking full autonomous execution."""
        now = utc_now_iso()
        with self._db.transaction() as conn:
            row = conn.execute("SELECT status FROM runs WHERE plan_id = ?;", (plan_id,)).fetchone()
            if row is None:
                raise ValidationBlockedError(f"Plan {plan_id!r} not found")
            conn.execute(
                "UPDATE runs SET status = 'confirmed', confirmed_at = ?, updated_at = ? WHERE plan_id = ?;",
                (now, now, plan_id),
            )
        return {"plan_id": plan_id, "status": "confirmed", "confirmed_at": now}

    def get_plan(self, plan_id: str) -> dict[str, Any]:
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE plan_id = ?;", (plan_id,)).fetchone()
        if row is None:
            raise ValidationBlockedError(f"Plan {plan_id!r} not found")
        out = dict(row)
        out["request"] = json.loads(out.pop("request_json", "{}") or "{}")
        out["summary"] = json.loads(out.pop("summary_json", "{}") or "{}")
        out["steps"] = self._run_repo.list_steps(plan_id)
        return out
