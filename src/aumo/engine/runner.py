"""Deterministic parallel execution engine (`L1 -> L2 -> L2_PLACEMENTS_READY -> Tools || L3`).

Key guarantees:
- Auto-upserts `apps` ledger on L1 (zero "unregistered app" deadlocks).
- Emits `L2PlacementsReady` immediately after L2 completes (dual mediation waits for
  L2 AdMob carrier units per D9).
- Runs **Branch A (Tools Engine) and Branch B (L3 Networks & Mediation) truly in parallel**.
- Scoped `ExternalBlockerError` pauses ONLY the affected platform; Tools Engine and sibling
  platforms finish uninterrupted.
- Supports `reconcile(plan_id)` (read-only recovery) and `release_uncertain(plan_id, step_id, reason)`.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

from aumo.core.errors import ExternalBlockerError, UncertainStateError, ValidationBlockedError
from aumo.core.models import AggregatorId, L2PlacementsReady, PlatformAppInfo
from aumo.storage.db import Database, utc_now_iso
from aumo.storage.repositories import AppRepo, AuditRepo, RunRepo

StepCallback = Callable[[dict[str, Any], L2PlacementsReady | None], Awaitable[dict[str, Any]]]
StepCompleteCallback = Callable[[dict[str, Any], dict[str, Any]], None]


class ExecutionHooks:
    """Injectable layer callbacks so unit tests verify concurrency & isolation deterministically."""

    def __init__(
        self,
        *,
        l1_handler: StepCallback | None = None,
        l2_handler: StepCallback | None = None,
        tools_handler: StepCallback | None = None,
        l3_handler: StepCallback | None = None,
        reconcile_handler: StepCallback | None = None,
        on_step_complete: StepCompleteCallback | None = None,
    ) -> None:
        self.l1_handler = l1_handler
        self.l2_handler = l2_handler
        self.tools_handler = tools_handler
        self.l3_handler = l3_handler
        self.reconcile_handler = reconcile_handler
        self.on_step_complete = on_step_complete


async def _default_noop(step: dict[str, Any], l2: L2PlacementsReady | None) -> dict[str, Any]:
    _ = step, l2
    return {"status": "ok", "noop": True}


class ExecutionRunner:
    """Executes confirmed plans with true `Tools || L3` parallelism and scoped blocker isolation."""

    def __init__(self, db: Database, *, hooks: ExecutionHooks | None = None) -> None:
        self._db = db
        self._run_repo = RunRepo(db)
        self._app_repo = AppRepo(db)
        self._audit_repo = AuditRepo(db)
        self._hooks = hooks or ExecutionHooks()

    def progress_snapshot(self, plan_id: str) -> dict[str, int]:
        """Count steps by status for bounded heartbeat progress reports."""
        steps = self._run_repo.list_steps(plan_id)
        counts: dict[str, int] = {
            "total_steps": len(steps),
            "ok": 0,
            "partial": 0,
            "pending": 0,
            "running": 0,
            "waiting_human": 0,
            "uncertain": 0,
            "failed": 0,
        }
        for s in steps:
            st = str(s.get("status") or "pending")
            counts[st] = counts.get(st, 0) + 1
        return counts

    async def execute_plan(
        self,
        plan_id: str,
        *,
        networks_filter: list[str] | None = None,
        layers_filter: list[str] | None = None,
        admob_carrier_ready: bool = True,
        time_budget_seconds: float | None = None,
        max_parallel_apps: int = 4,
    ) -> dict[str, Any]:
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE plan_id = ?;", (plan_id,)).fetchone()
        if row is None:
            raise ValidationBlockedError(f"Plan {plan_id!r} not found")
        if row["status"] not in ("confirmed", "waiting_human", "running", "in_progress"):
            raise ValidationBlockedError(
                f"Plan {plan_id!r} must be confirmed before execute (current status={row['status']!r})"
            )

        started_mono = time.monotonic()
        deadline = (
            started_mono + time_budget_seconds
            if time_budget_seconds is not None and time_budget_seconds > 0
            else None
        )

        def _budget_exceeded() -> bool:
            return deadline is not None and time.monotonic() >= deadline

        def _collect_copyable_outputs() -> list[dict[str, Any]]:
            outputs: list[dict[str, Any]] = []
            for st in self._run_repo.list_steps(plan_id):
                if st.get("status") != "ok":
                    continue
                try:
                    rcpt = json.loads(str(st.get("receipt_json") or "{}"))
                except json.JSONDecodeError:
                    continue
                if not isinstance(rcpt, dict):
                    continue
                layer = str(st.get("layer") or "")
                plat = str(st.get("platform") or "")
                pkg_name = str(st.get("app_package") or "")
                if layer == "l2" and plat == "max" and rcpt.get("copyable_units_block"):
                    outputs.append(
                        {
                            "type": "max_units",
                            "package_name": pkg_name,
                            "copyable_units_block": str(rcpt["copyable_units_block"]),
                        }
                    )
                elif layer == "l1" and plat == "admob":
                    admob_id = str(rcpt.get("admob_app_id") or rcpt.get("external_app_id") or "").strip()
                    if admob_id:
                        outputs.append(
                            {
                                "type": "admob_app_id",
                                "package_name": pkg_name,
                                "admob_app_id": admob_id,
                            }
                        )
            return outputs

        def _yield_slice(blockers: list[dict[str, Any]]) -> dict[str, Any]:
            snap = self.progress_snapshot(plan_id)
            slice_summary: dict[str, Any] = {
                "plan_id": plan_id,
                "status": "in_progress",
                "should_report_progress": True,
                "elapsed_seconds": round(time.monotonic() - started_mono, 2),
                "progress": snap,
                "blocker_count": len(blockers),
                "blockers": blockers,
            }
            copyable = _collect_copyable_outputs()
            if copyable:
                slice_summary["copyable_outputs"] = copyable
            ts = utc_now_iso()
            with self._db.transaction() as conn:
                conn.execute(
                    "UPDATE runs SET status = 'running', summary_json = ?, updated_at = ? WHERE plan_id = ?;",
                    (json.dumps(slice_summary, ensure_ascii=False), ts, plan_id),
                )
            return slice_summary

        request = json.loads(str(row["request_json"] or "{}"))
        apps = list(request.get("apps") or [])
        meds = [str(m) for m in (request.get("mediation_platforms") or [])]
        allow_layers = {x.lower() for x in layers_filter} if layers_filter else None
        allow_nets = {x.lower() for x in networks_filter} if networks_filter else None

        now = utc_now_iso()
        with self._db.transaction() as conn:
            conn.execute("UPDATE runs SET status = 'running', updated_at = ? WHERE plan_id = ?;", (now, plan_id))

        all_blockers: list[dict[str, Any]] = []
        has_uncertain = False

        app_sem = asyncio.Semaphore(max(1, max_parallel_apps))

        async def _execute_single_app(app: dict[str, Any]) -> tuple[list[dict[str, Any]], bool, bool]:
            app_blockers: list[dict[str, Any]] = []
            app_uncertain = False

            if _budget_exceeded() and self.progress_snapshot(plan_id)["pending"] > 0:
                return app_blockers, app_uncertain, True

            pkg = str(app.get("package_name") or "")
            # Auto-upsert app ledger so new apps never hit "unregistered" deadlocks.
            self._app_repo.upsert_app(
                package_name=pkg,
                product_id=str(app.get("product_id") or ""),
                internal_code=str(app.get("internal_code") or ""),
                app_name=str(app.get("app_name") or ""),
                category=str(app.get("category") or ""),
                store_url=str(app.get("store_url") or ""),
                domain=str(app.get("domain") or ""),
                icon_url=str(app.get("icon_url") or ""),
            )

            steps = [s for s in self._run_repo.list_steps(plan_id) if s["app_package"] == pkg]
            agg_names = {"topon", "admob", "max"}
            is_max_pipeline = bool(meds) and all(m.lower() == "max" for m in meds)
            l1_steps = [s for s in steps if s["layer"] == "l1" and (not allow_layers or "l1" in allow_layers)]
            l2_steps = [s for s in steps if s["layer"] == "l2" and (not allow_layers or "l2" in allow_layers)]
            tools_steps = [s for s in steps if s["layer"] == "tools" and (not allow_layers or "tools" in allow_layers)]
            l3_steps = [
                s
                for s in steps
                if s["layer"] == "l3"
                and (not allow_layers or "l3" in allow_layers)
                and (not allow_nets or str(s["platform"]).lower() in allow_nets)
            ]

            if is_max_pipeline:
                plan_agg_names = {m.lower() for m in meds}
                l1_agg_steps = [s for s in l1_steps if str(s["platform"]).lower() in plan_agg_names]
                l1_net_steps = [
                    s
                    for s in l1_steps
                    if str(s["platform"]).lower() not in plan_agg_names
                    and (not allow_nets or str(s["platform"]).lower() in allow_nets)
                ]
                l3_net_steps = [s for s in l3_steps if str(s["platform"]).lower() not in plan_agg_names]
                l3_agg_steps = [s for s in l3_steps if str(s["platform"]).lower() in plan_agg_names]

                # Step 1: MAX L1 app
                platform_apps: dict[str, PlatformAppInfo] = {}
                if l1_agg_steps:
                    l1_agg_outcomes = await asyncio.gather(
                        *[self._run_step(plan_id, s, self._hooks.l1_handler or _default_noop, None) for s in l1_agg_steps]
                    )
                    for s, out in zip(l1_agg_steps, l1_agg_outcomes, strict=True):
                        if out["status"] == "waiting_human":
                            app_blockers.append(out)
                        elif out["status"] == "uncertain":
                            app_uncertain = True
                        elif s["platform"] in agg_names:
                            rcpt = out.get("receipt") or {}
                            platform_apps[s["platform"]] = PlatformAppInfo(
                                platform=AggregatorId(s["platform"]),
                                app_id=str(rcpt.get("external_app_id") or pkg),
                                app_key=str(rcpt.get("app_key") or ""),
                            )

                # Step 2: MAX L2 ad units
                if _budget_exceeded() and any(
                    s["status"] != "ok" for s in l2_steps + tools_steps + l1_net_steps + l3_steps
                ):
                    return app_blockers, app_uncertain, True
                l2_outcomes = await asyncio.gather(
                    *[self._run_step(plan_id, s, self._hooks.l2_handler or _default_noop, None) for s in l2_steps]
                )
                l2_units_by_role: dict[str, str] = {}
                for _s, out in zip(l2_steps, l2_outcomes, strict=True):
                    if out["status"] == "waiting_human":
                        app_blockers.append(out)
                    elif out["status"] == "uncertain":
                        app_uncertain = True
                    else:
                        units = (out.get("receipt") or {}).get("units") or {}
                        if isinstance(units, dict):
                            l2_units_by_role.update({str(k): str(v) for k, v in units.items()})

                agg_enums = [AggregatorId(m) for m in meds if m in agg_names]
                l2_contract = L2PlacementsReady(
                    product_id=str(app.get("product_id") or ""),
                    package_name=pkg,
                    internal_code=str(app.get("internal_code") or ""),
                    mediation_platforms=agg_enums,
                    platform_apps=platform_apps,
                    l2_units_by_role=l2_units_by_role,
                    market_platforms=list(app.get("market_platforms") or []),
                )

                # Step 3: Tools Engine config (strictly BEFORE any ad network L1/L3)
                if _budget_exceeded() and any(
                    s["status"] != "ok" for s in tools_steps + l1_net_steps + l3_steps
                ):
                    return app_blockers, app_uncertain, True
                if tools_steps:
                    t_outcomes = await asyncio.gather(
                        *[
                            self._run_step(plan_id, ts, self._hooks.tools_handler or _default_noop, l2_contract)
                            for ts in tools_steps
                        ]
                    )
                    for out in t_outcomes:
                        if out["status"] == "waiting_human":
                            app_blockers.append(out)
                        elif out["status"] == "uncertain":
                            app_uncertain = True

                # Step 4: Ad networks L1 app creation
                if _budget_exceeded() and any(s["status"] != "ok" for s in l1_net_steps + l3_steps):
                    return app_blockers, app_uncertain, True
                if l1_net_steps:
                    n1_outcomes = await asyncio.gather(
                        *[self._run_step(plan_id, s, self._hooks.l1_handler or _default_noop, None) for s in l1_net_steps]
                    )
                    for out in n1_outcomes:
                        if out["status"] == "waiting_human":
                            app_blockers.append(out)
                        elif out["status"] == "uncertain":
                            app_uncertain = True

                # Step 5: Ad networks L3 placement creation
                if _budget_exceeded() and any(s["status"] != "ok" for s in l3_steps):
                    return app_blockers, app_uncertain, True
                if l3_net_steps:
                    n3_outcomes = await asyncio.gather(
                        *[
                            self._run_step(plan_id, ls, self._hooks.l3_handler or _default_noop, l2_contract)
                            for ls in l3_net_steps
                        ]
                    )
                    for out in n3_outcomes:
                        if out["status"] == "waiting_human":
                            app_blockers.append(out)
                        elif out["status"] == "uncertain":
                            app_uncertain = True

                # Step 6: Bind ad network placements to MAX ad units
                if _budget_exceeded() and any(s["status"] != "ok" for s in l3_agg_steps):
                    return app_blockers, app_uncertain, True
                if l3_agg_steps:
                    latest_pkg_steps = [
                        s for s in self._run_repo.list_steps(plan_id) if s["app_package"] == pkg
                    ]
                    upstream_incomplete = any(
                        str(s["status"]) != "ok"
                        for s in latest_pkg_steps
                        if s["layer"] == "l3" and str(s["platform"]).lower() not in plan_agg_names
                    )
                    agg_success_status = "partial" if upstream_incomplete else "ok"
                    m3_outcomes = await asyncio.gather(
                        *[
                            self._run_step(
                                plan_id,
                                ls,
                                self._hooks.l3_handler or _default_noop,
                                l2_contract,
                                success_status=agg_success_status,
                            )
                            for ls in l3_agg_steps
                        ]
                    )
                    for out in m3_outcomes:
                        if out["status"] == "waiting_human":
                            app_blockers.append(out)
                        elif out["status"] == "uncertain":
                            app_uncertain = True
                return app_blockers, app_uncertain, False

            # L1: parallel aggregator + network app creation (TopOn / AdMob / Dual)
            l1_outcomes = await asyncio.gather(
                *[self._run_step(plan_id, s, self._hooks.l1_handler or _default_noop, None) for s in l1_steps]
            )
            platform_apps = {}
            for s, out in zip(l1_steps, l1_outcomes, strict=True):
                if out["status"] == "waiting_human":
                    app_blockers.append(out)
                elif out["status"] == "uncertain":
                    app_uncertain = True
                elif s["platform"] in ("topon", "admob", "max"):
                    rcpt = out.get("receipt") or {}
                    platform_apps[s["platform"]] = PlatformAppInfo(
                        platform=AggregatorId(s["platform"]),
                        app_id=str(rcpt.get("external_app_id") or pkg),
                        app_key=str(rcpt.get("app_key") or ""),
                    )

            # L2: aggregator placements/units
            if _budget_exceeded() and any(s["status"] != "ok" for s in l2_steps + tools_steps + l3_steps):
                return app_blockers, app_uncertain, True
            l2_outcomes = await asyncio.gather(
                *[self._run_step(plan_id, s, self._hooks.l2_handler or _default_noop, None) for s in l2_steps]
            )
            l2_units_by_role = {}
            admob_l2_blocked = False
            for s, out in zip(l2_steps, l2_outcomes, strict=True):
                if out["status"] == "waiting_human":
                    app_blockers.append(out)
                    if s["platform"] == "admob":
                        admob_l2_blocked = True
                elif out["status"] == "uncertain":
                    app_uncertain = True
                    if s["platform"] == "admob":
                        admob_l2_blocked = True
                else:
                    units = (out.get("receipt") or {}).get("units") or {}
                    if isinstance(units, dict):
                        l2_units_by_role.update({str(k): str(v) for k, v in units.items()})

            # Emit pure-data `L2_PLACEMENTS_READY` contract.
            agg_enums = [AggregatorId(m) for m in meds if m in ("topon", "admob", "max")]
            l2_contract = L2PlacementsReady(
                product_id=str(app.get("product_id") or ""),
                package_name=pkg,
                internal_code=str(app.get("internal_code") or ""),
                mediation_platforms=agg_enums,
                platform_apps=platform_apps,
                l2_units_by_role=l2_units_by_role,
                market_platforms=list(app.get("market_platforms") or []),
            )

            # Per D9: dual mediation (topon+admob) waits for L2 AdMob carrier units before parallel Tools.
            is_dual = "topon" in meds and "admob" in meds
            hold_tools = is_dual and (not admob_carrier_ready or admob_l2_blocked)

            async def _run_branch_a(
                _pkg: str = pkg,
                _tools_steps: list[dict[str, Any]] = tools_steps,
                _hold: bool = hold_tools,
                _contract: L2PlacementsReady = l2_contract,
            ) -> list[dict[str, Any]]:
                if not _tools_steps:
                    return []
                if _hold:
                    held: list[dict[str, Any]] = []
                    for ts in _tools_steps:
                        self._run_repo.upsert_step(
                            plan_id=plan_id,
                            app_package=_pkg,
                            layer="tools",
                            platform=str(ts["platform"]),
                            unit_key=str(ts["unit_key"]),
                            status="waiting_human",
                            blocker_kind="admob_manual_units",
                            blocker_detail={"message": "Dual mediation waiting for L2 AdMob carrier units"},
                        )
                        held.append(
                            {
                                "status": "waiting_human",
                                "platform": str(ts["platform"]),
                                "blocker_kind": "admob_manual_units",
                                "message": "Dual mediation waiting for L2 AdMob carrier units",
                            }
                        )
                    return held
                return list(
                    await asyncio.gather(
                        *[
                            self._run_step(plan_id, ts, self._hooks.tools_handler or _default_noop, _contract)
                            for ts in _tools_steps
                        ]
                    )
                )

            async def _run_branch_b(
                _l3_steps: list[dict[str, Any]] = l3_steps,
                _contract: L2PlacementsReady = l2_contract,
            ) -> list[dict[str, Any]]:
                if not _l3_steps:
                    return []
                agg_names_b = {"topon", "admob", "max"}
                l3_net_steps_b = [s for s in _l3_steps if str(s["platform"]).lower() not in agg_names_b]
                l3_agg_steps_b = [s for s in _l3_steps if str(s["platform"]).lower() in agg_names_b]
                outcomes_b: list[dict[str, Any]] = []
                if l3_net_steps_b:
                    outcomes_b.extend(
                        await asyncio.gather(
                            *[
                                self._run_step(plan_id, ls, self._hooks.l3_handler or _default_noop, _contract)
                                for ls in l3_net_steps_b
                            ]
                        )
                    )
                if l3_agg_steps_b:
                    latest_pkg_steps_b = [
                        s for s in self._run_repo.list_steps(plan_id) if s["app_package"] == pkg
                    ]
                    upstream_incomplete_b = any(
                        str(s["status"]) != "ok"
                        for s in latest_pkg_steps_b
                        if s["layer"] == "l3" and str(s["platform"]).lower() not in agg_names_b
                    )
                    agg_success_status_b = "partial" if upstream_incomplete_b else "ok"
                    outcomes_b.extend(
                        await asyncio.gather(
                            *[
                                self._run_step(
                                    plan_id,
                                    ls,
                                    self._hooks.l3_handler or _default_noop,
                                    _contract,
                                    success_status=agg_success_status_b,
                                )
                                for ls in l3_agg_steps_b
                            ]
                        )
                    )
                return outcomes_b

            # TRUE PARALLEL FORK: Tools Engine || (L3 Networks -> L3 Aggregators).
            if _budget_exceeded() and any(s["status"] != "ok" for s in tools_steps + l3_steps):
                return app_blockers, app_uncertain, True
            branch_a_outcomes, branch_b_outcomes = await asyncio.gather(_run_branch_a(), _run_branch_b())
            for out in branch_a_outcomes + branch_b_outcomes:
                if out["status"] == "waiting_human":
                    app_blockers.append(out)
                elif out["status"] == "uncertain":
                    app_uncertain = True
            return app_blockers, app_uncertain, False

        async def _run_bounded(app: dict[str, Any]) -> tuple[list[dict[str, Any]], bool, bool]:
            async with app_sem:
                return await _execute_single_app(app)

        app_outcomes = await asyncio.gather(*[_run_bounded(app) for app in apps])
        any_yielded = False
        for app_blockers, app_uncertain, app_yielded in app_outcomes:
            all_blockers.extend(app_blockers)
            has_uncertain = has_uncertain or app_uncertain
            any_yielded = any_yielded or app_yielded
        if any_yielded and self.progress_snapshot(plan_id)["pending"] > 0:
            return _yield_slice(all_blockers)

        final_snap = self.progress_snapshot(plan_id)
        has_partial = final_snap.get("partial", 0) > 0
        final_status = (
            "uncertain"
            if has_uncertain
            else "waiting_human"
            if (all_blockers or has_partial)
            else "completed"
        )
        summary: dict[str, Any] = {
            "plan_id": plan_id,
            "status": final_status,
            "should_report_progress": False,
            "elapsed_seconds": round(time.monotonic() - started_mono, 2),
            "progress": final_snap,
            "blocker_count": len(all_blockers),
            "blockers": all_blockers,
        }
        copyable = _collect_copyable_outputs()
        if copyable:
            summary["copyable_outputs"] = copyable
        end_now = utc_now_iso()
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE runs SET status = ?, summary_json = ?, updated_at = ? WHERE plan_id = ?;",
                (final_status, json.dumps(summary, ensure_ascii=False), end_now, plan_id),
            )
        self._audit_repo.record(
            action="execute_plan",
            target_type="run",
            target_id=plan_id,
            status=final_status,
            detail={"blocker_count": len(all_blockers)},
        )
        return summary

    async def _run_step(
        self,
        plan_id: str,
        step: dict[str, Any],
        handler: StepCallback,
        l2_contract: L2PlacementsReady | None,
        *,
        success_status: str = "ok",
    ) -> dict[str, Any]:
        pkg = str(step["app_package"])
        layer = str(step["layer"])
        platform = str(step["platform"])
        unit_key = str(step["unit_key"])

        if step["status"] == "ok":
            return {"status": "ok", "platform": platform, "receipt": json.loads(str(step["receipt_json"] or "{}"))}

        try:
            receipt = await handler(step, l2_contract)
            self._run_repo.upsert_step(
                plan_id=plan_id,
                app_package=pkg,
                layer=layer,
                platform=platform,
                unit_key=unit_key,
                status=success_status,
                receipt=receipt,
            )
            if self._hooks.on_step_complete is not None:
                self._hooks.on_step_complete(step, receipt)
            return {"status": success_status, "platform": platform, "receipt": receipt}
        except ExternalBlockerError as exc:
            self._run_repo.upsert_step(
                plan_id=plan_id,
                app_package=pkg,
                layer=layer,
                platform=platform,
                unit_key=unit_key,
                status="waiting_human",
                blocker_kind=exc.kind.value,
                blocker_detail=exc.details,
            )
            return {
                "status": "waiting_human",
                "platform": platform,
                "blocker_kind": exc.kind.value,
                "message": exc.message,
            }
        except UncertainStateError as exc:
            self._run_repo.upsert_step(
                plan_id=plan_id,
                app_package=pkg,
                layer=layer,
                platform=platform,
                unit_key=unit_key,
                status="uncertain",
                blocker_detail={"message": exc.message},
            )
            return {"status": "uncertain", "platform": platform, "message": exc.message}

    def _refresh_run_status_after_recovery(self, plan_id: str) -> None:
        all_steps = self._run_repo.list_steps(plan_id)
        if any(s["status"] == "uncertain" for s in all_steps):
            return
        new_status = "waiting_human" if any(s["status"] == "waiting_human" for s in all_steps) else "confirmed"
        now = utc_now_iso()
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE runs SET status = ?, updated_at = ? WHERE plan_id = ? AND status = 'uncertain';",
                (new_status, now, plan_id),
            )

    async def reconcile(self, plan_id: str) -> dict[str, Any]:
        """Read-only recovery for `uncertain` steps (never replays mutating requests)."""
        steps = [s for s in self._run_repo.list_steps(plan_id) if s["status"] == "uncertain"]
        resolved = 0
        for s in steps:
            if self._hooks.reconcile_handler is not None:
                receipt = await self._hooks.reconcile_handler(s, None)
                if receipt.get("found"):
                    self._run_repo.upsert_step(
                        plan_id=plan_id,
                        app_package=str(s["app_package"]),
                        layer=str(s["layer"]),
                        platform=str(s["platform"]),
                        unit_key=str(s["unit_key"]),
                        status="ok",
                        receipt=receipt,
                    )
                    resolved += 1
        self._refresh_run_status_after_recovery(plan_id)
        return {"plan_id": plan_id, "uncertain_checked": len(steps), "resolved": resolved}

    def release_uncertain(self, plan_id: str, step_id: int, *, reason: str) -> dict[str, Any]:
        """Explicit human escape hatch releasing a stuck `uncertain` step back to `pending`."""
        now = utc_now_iso()
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT id, status FROM run_steps WHERE id = ? AND plan_id = ?;",
                (step_id, plan_id),
            ).fetchone()
            if row is None:
                raise ValidationBlockedError(f"Step {step_id} not found in plan {plan_id!r}")
            conn.execute(
                "UPDATE run_steps SET status = 'pending', blocker_kind = '', blocker_detail_json = ?, updated_at = ? WHERE id = ?;",
                (json.dumps({"released_reason": reason}, ensure_ascii=False), now, step_id),
            )
        self._refresh_run_status_after_recovery(plan_id)
        self._audit_repo.record(
            action="release_uncertain",
            target_type="run_step",
            target_id=str(step_id),
            status="ok",
            detail={"plan_id": plan_id, "reason": reason},
        )
        return {"plan_id": plan_id, "step_id": step_id, "status": "pending"}
