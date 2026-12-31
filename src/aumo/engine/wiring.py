"""Concrete orchestration wiring connecting templates, vault, adapters, and Tools Engine.

Keeps `ExecutionRunner` pure and testable while offering a single production-grade
wiring layer (`OrchestratorWiring.build_hooks(plan_id)`) usable by both live cutover
and realistic offline `httpx.MockTransport` + `FakeBrowserDriver` E2E simulations.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from aumo.auth.middleware import AuthMiddleware
from aumo.core.config import ExternalYamlConfig
from aumo.core.errors import (
    AumoError,
    ExternalBlockerError,
    ExternalBlockerKind,
    ValidationBlockedError,
)
from aumo.core.models import (
    AdFormat,
    AggregatorId,
    L2PlacementsReady,
    MixFormat,
    PlatformAppInfo,
)
from aumo.core.rate_limit import RateLimiter, TokenBucketRateLimiter
from aumo.engine.runner import ExecutionHooks, StepCompleteCallback
from aumo.platforms.aggregators.admob import AdMobAdapter
from aumo.platforms.aggregators.max import MaxAdapter, format_max_units_copyable_block
from aumo.platforms.aggregators.topon import TopOnAdapter
from aumo.platforms.base import (
    AdapterContext,
    AppCreateRequest,
    BasePlatformAdapter,
    BindingRequest,
    MaxBidFloorSpec,
    MaxCountryTargeting,
    MaxNetworkBindingSpec,
    MediationGroupPatchRequest,
    MediationLinePatch,
    PlacementCreateRequest,
    SourceSpec,
    TrafficGroupRule,
    TrafficGroupSpec,
)
from aumo.platforms.browser_runtime import BrowserDriver
from aumo.platforms.networks.admob_source import AdMobSourceAdapter
from aumo.platforms.networks.bidmachine import BidMachineAdapter
from aumo.platforms.networks.bigo import BigoAdapter
from aumo.platforms.networks.dt_exchange import DtExchangeAdapter
from aumo.platforms.networks.kwai import KwaiAdapter
from aumo.platforms.networks.liftoff import LiftoffAdapter
from aumo.platforms.networks.mintegral import MintegralAdapter
from aumo.platforms.networks.pangle import PangleAdapter
from aumo.platforms.networks.unity import UnityAdapter
from aumo.storage.db import Database, utc_now_iso
from aumo.storage.leases import CrossProcessCoordinator
from aumo.storage.repositories import AccountRepo, AppRepo, AssetRepo, ProfileRepo, TemplateRepo
from aumo.templates.composer import ResolvedBundle, TemplateComposer
from aumo.templates.models import L2PlacementSpec, TemplateBundleSpec
from aumo.tools_engine.client import ToolsEngineClient
from aumo.tools_engine.compilers.base import (
    ToolsCompileRequest,
    ToolsSpaceCard,
    config_identity_tuple,
)

AGGREGATOR_PLATFORMS = frozenset({"topon", "admob", "max"})

_DEFAULT_NW_FIRM_IDS: dict[str, int] = {
    "admob_source": 2,
    "mintegral": 6,
    "unity": 12,
    "liftoff": 13,
    "dt_exchange": 37,
    "pangle": 50,
    "bigo": 59,
    "bidmachine": 65,
    "kwai": 77,
}

_FORMAT_TO_MAX_KEY_SUFFIX: dict[str, str] = {
    "admob": "ADMOB_BIDDING",
    "mintegral": "MINTEGRAL_BIDDING",
    "unity": "UNITY_BIDDING",
    "bidmachine": "BIDMACHINE_BIDDING",
    "liftoff": "VUNGLE_BIDDING",
    "pangle": "TIKTOK_BIDDING",
    "bigo": "BIGO_BIDDING",
    "dt_exchange": "FYBER_NETWORK",
}


class OrchestratorWiring:
    """Builds concrete `ExecutionHooks` driven by persisted DB accounts, profiles, and bundles."""

    def __init__(
        self,
        db: Database,
        config: ExternalYamlConfig,
        account_repo: AccountRepo,
        *,
        http_client: httpx.AsyncClient | None = None,
        browser_driver: BrowserDriver | None = None,
        tools_client: ToolsEngineClient | None = None,
        rate_limiter: RateLimiter | None = None,
        coordinator: CrossProcessCoordinator | None = None,
        worker_owner: str = "local",
        auth_middleware: AuthMiddleware | None = None,
        max_backoff_seconds: tuple[float, ...] = (0.01, 0.02),
    ) -> None:
        self._db = db
        self._config = config
        self._account_repo = account_repo
        self._profile_repo = ProfileRepo(db)
        self._app_repo = AppRepo(db)
        self._asset_repo = AssetRepo(db)
        self._template_repo = TemplateRepo(db)
        self._http_client = http_client
        self._browser_driver = browser_driver
        self._tools_client = tools_client
        self._rate_limiter: RateLimiter = rate_limiter or TokenBucketRateLimiter(
            requests_per_minute=600,
            min_interval_seconds=0.0,
        )
        self._coordinator = coordinator
        self._worker_owner = worker_owner
        self._auth = auth_middleware or AuthMiddleware()
        self._max_backoff_seconds = max_backoff_seconds

    # ---------------- Account & Adapter Resolution ----------------

    def resolve_account(self, profile_slug: str, platform: str) -> dict[str, Any]:
        """Load account metadata and decrypted AES-GCM secrets for `(profile, platform)`."""
        account_id: int | None = None
        if profile_slug:
            profile = self._profile_repo.get_profile(profile_slug)
            if profile is not None:
                binding = (profile.get("bindings") or {}).get(platform)
                if binding is not None:
                    account_id = int(binding["account_id"])
        if account_id is None:
            candidates = AccountRepo.list_accounts_metadata(self._db, platform=platform)
            if not candidates:
                raise ValidationBlockedError(
                    f"No account configured for platform={platform!r} (profile={profile_slug!r})"
                )
            account_id = int(candidates[0]["id"])

        row = self._account_repo.get_account(account_id)
        meta = json.loads(str(row.get("metadata_json") or "{}"))
        creds: dict[str, Any] = {}
        with self._db.connect() as conn:
            sec_rows = conn.execute(
                "SELECT secret_kind FROM account_secrets WHERE account_id = ?;",
                (account_id,),
            ).fetchall()
        # Process API/token credentials before login_password so API username/password
        # take precedence over portal credentials on platforms like BidMachine.
        ordered_kinds = sorted(
            (str(sr["secret_kind"]) for sr in sec_rows),
            key=lambda k: (1 if k == "login_password" else 0, k),
        )
        for kind in ordered_kinds:
            payload = self._account_repo.get_secret(account_id, kind)
            if not isinstance(payload, dict):
                continue
            if kind == "browser_session":
                creds["browser_session"] = payload
                continue
            if kind == "login_password":
                creds["login_password"] = payload
                creds.setdefault("browser", payload)
                creds.setdefault("portal", payload)
                for k, v in payload.items():
                    creds.setdefault(k, v)
                continue
            if len(payload) == 1:
                only_val = next(iter(payload.values()))
                if isinstance(only_val, (str, int, float)):
                    creds[kind] = str(only_val)
                    for k, v in payload.items():
                        creds.setdefault(k, v)
                    continue
            creds[kind] = payload
            if kind == "api_key":
                creds.setdefault("api_credentials", payload)
            for k, v in payload.items():
                creds.setdefault(k, v)
        return {
            "account_id": account_id,
            "platform": platform,
            "label": str(row.get("label") or ""),
            "external_account_id": str(row.get("external_account_id") or ""),
            "metadata": meta,
            "credentials": creds,
        }

    def build_adapter(self, profile_slug: str, platform: str) -> BasePlatformAdapter:
        """Instantiate the concrete platform adapter with resolved account credentials."""
        acct = self.resolve_account(profile_slug, platform)
        meta = dict(acct["metadata"])
        account_id = int(acct["account_id"])

        def _persist_browser_session(state: dict[str, Any], _aid: int = account_id) -> None:
            if isinstance(state, dict) and state:
                self._account_repo.put_secret(_aid, "browser_session", state)

        ctx = AdapterContext(
            account_id=account_id,
            credentials=dict(acct["credentials"]),
            write_policy=self._config.write_policy,
            auth=self._auth,
            rate_limiter=self._rate_limiter,
            http_client=self._http_client,
            disabled_platforms=tuple(self._config.platform_policies.disabled_platforms),
            on_session_refreshed=_persist_browser_session,
        )
        ext_id = str(acct["external_account_id"])
        creds = dict(acct["credentials"])
        if platform == "topon":
            return TopOnAdapter(
                ctx,
                browser_driver=self._browser_driver,
                shared_placement_api_whitelisted=bool(meta.get("shared_placement_api_whitelisted", False)),
            )
        if platform == "admob":
            return AdMobAdapter(
                ctx,
                publisher_id=str(creds.get("publisher_id") or ext_id or "pub-0000000000000000"),
                enable_v1alpha_google_bidding=bool(meta.get("enable_v1alpha_google_bidding", False)),
            )
        if platform == "max":
            return MaxAdapter(ctx, backoff_seconds=self._max_backoff_seconds)
        if platform == "mintegral":
            return MintegralAdapter(ctx, browser_driver=self._browser_driver)
        if platform == "pangle":
            return PangleAdapter(
                ctx,
                l2_mode=self._config.platform_policies.pangle_l2_mode,
                browser_driver=self._browser_driver,
            )
        if platform == "bigo":
            return BigoAdapter(
                ctx,
                browser_driver=self._browser_driver,
                allow_api_app_create=self._config.platform_policies.bigo_allow_api_app_create,
            )
        if platform == "liftoff":
            return LiftoffAdapter(ctx, browser_driver=self._browser_driver)
        if platform == "bidmachine":
            return BidMachineAdapter(
                ctx,
                source_id=str(creds.get("source_id") or ext_id),
                max_source_uuid=str(meta.get("max_source_uuid") or ""),
            )
        if platform == "unity":
            return UnityAdapter(
                ctx,
                org_id=str(creds.get("organization_core_id") or creds.get("org_id") or ext_id),
            )
        if platform == "dt_exchange":
            return DtExchangeAdapter(
                ctx,
                publisher_id=str(creds.get("publisher_id") or ext_id),
            )
        if platform == "kwai":
            return KwaiAdapter(ctx, publisher_id=str(creds.get("publisher_id") or ext_id))
        if platform == "admob_source":
            return AdMobSourceAdapter(
                ctx,
                publisher_id=str(creds.get("publisher_id") or ext_id or "pub-0000000000000000"),
            )
        raise ValidationBlockedError(f"Unsupported platform {platform!r}")

    # ---------------- Template Bundle Resolution ----------------

    def _load_bundle_context(self, bundle_key: str) -> tuple[ResolvedBundle | None, dict[str, L2PlacementSpec]]:
        if not bundle_key:
            return None, {}
        bundle_row = self._template_repo.get_bundle(bundle_key)
        if bundle_row is None:
            return None, {}
        refs = dict(bundle_row.get("atom_refs") or {})
        spec = TemplateBundleSpec(
            bundle_key=str(bundle_row["bundle_key"]),
            version=int(bundle_row["version"]),
            name=str(bundle_row["name"]),
            category=str(bundle_row.get("category") or ""),
            mediation_platforms=list(bundle_row.get("mediation_platforms") or []),
            l1_profile_ref=str(refs.get("l1_profile_ref") or ""),
            l2_placement_refs=list(refs.get("l2_placement_refs") or []),
            l3_traffic_group_refs=list(refs.get("l3_traffic_group_refs") or []),
            l4_source_floor_refs=list(refs.get("l4_source_floor_refs") or []),
            l5_tools_space_refs=list(refs.get("l5_tools_space_refs") or []),
        )
        atom_map: dict[str, dict[str, Any]] = {}
        for atom in self._template_repo.list_atoms():
            k = str(atom["atom_key"])
            v = int(atom["version"])
            atom_map[f"{k}@{v}"] = atom
            atom_map.setdefault(k, atom)
        resolved = TemplateComposer.compose(spec, atom_map)

        l2_by_agg: dict[str, L2PlacementSpec] = {}
        for ref in spec.l2_placement_refs:
            raw_atom = atom_map.get(ref) or atom_map.get(ref.split("@", 1)[0])
            if raw_atom is not None:
                l2_spec = L2PlacementSpec.model_validate(raw_atom["spec"])
                l2_by_agg[l2_spec.aggregator] = l2_spec
        return resolved, l2_by_agg

    def _load_plan_request(self, plan_id: str) -> dict[str, Any]:
        with self._db.connect() as conn:
            row = conn.execute("SELECT request_json FROM runs WHERE plan_id = ?;", (plan_id,)).fetchone()
        if row is None:
            raise ValidationBlockedError(f"Plan {plan_id!r} not found")
        parsed: dict[str, Any] = json.loads(str(row["request_json"] or "{}"))
        return parsed

    @staticmethod
    def _find_app_entry(request: dict[str, Any], pkg: str) -> dict[str, Any]:
        for a in request.get("apps") or []:
            if str(a.get("package_name") or "") == pkg:
                return dict(a)
        return {"package_name": pkg}

    @staticmethod
    def _parse_asset_payload(asset: dict[str, Any]) -> dict[str, Any]:
        raw = asset.get("payload_json")
        if isinstance(raw, dict):
            return raw
        if isinstance(raw, str) and raw.strip():
            try:
                val = json.loads(raw)
                return val if isinstance(val, dict) else {}
            except json.JSONDecodeError:
                return {}
        return {}

    def _assets_for_layer(self, app_id: int, platform: str, layer: str) -> list[dict[str, Any]]:
        return [
            a
            for a in self._asset_repo.list_for_app(app_id, asset_layer=layer)
            if str(a["platform"]) == platform
        ]

    # ---------------- Hook Factory ----------------

    def build_hooks(
        self,
        plan_id: str,
        *,
        branch_delay_s: float = 0.0,
        confirmed_update_remote_ids: list[str] | None = None,
        on_step_complete: StepCompleteCallback | None = None,
    ) -> ExecutionHooks:
        """Build real `ExecutionHooks` scoped to `plan_id`."""
        request = self._load_plan_request(plan_id)
        bundle_key = str(request.get("bundle_key") or "")
        meds = [str(m) for m in (request.get("mediation_platforms") or [])]
        nets = [str(n) for n in (request.get("networks") or [])]
        resolved_bundle, l2_by_agg = self._load_bundle_context(bundle_key)
        confirmed_remote_ids = [
            str(rid).strip() for rid in (confirmed_update_remote_ids or []) if str(rid).strip()
        ]

        async def l1_handler(step: dict[str, Any], _l2: L2PlacementsReady | None) -> dict[str, Any]:
            pkg = str(step["app_package"])
            plat = str(step["platform"])
            app_entry = self._find_app_entry(request, pkg)
            profile_slug = str(app_entry.get("resolved_profile") or "")
            app_row = self._app_repo.get_by_package(pkg)
            if app_row is None:
                app_row = self._app_repo.upsert_app(package_name=pkg)
            app_id = int(app_row["id"])

            existing = self._assets_for_layer(app_id, plat, "l1_app")
            if existing:
                row = existing[0]
                payload = self._parse_asset_payload(row)
                reused_out: dict[str, Any] = {
                    "platform": plat,
                    "external_app_id": str(row["external_id"]),
                    "app_key": str(row["external_secondary_id"] or payload.get("app_key") or ""),
                    "reused": True,
                }
                if plat == "admob":
                    reused_out["admob_app_id"] = str(row["external_id"])
                return reused_out

            acct = self.resolve_account(profile_slug, plat)
            if plat == "max":
                # MAX has no separate L1 app-create API; app identity is package_name.
                self._asset_repo.upsert_asset(
                    app_id=app_id,
                    platform="max",
                    account_id=int(acct["account_id"]),
                    asset_layer="l1_app",
                    asset_role="app",
                    external_id=pkg,
                    payload={"source": "package_name"},
                )
                return {"platform": "max", "external_app_id": pkg, "reused": False}

            adapter = self.build_adapter(profile_slug, plat)
            if not adapter.capabilities.supports_app_create:
                ext_val = str(acct["metadata"].get("max_source_uuid") or acct["external_account_id"] or pkg)
                self._asset_repo.upsert_asset(
                    app_id=app_id,
                    platform=plat,
                    account_id=int(acct["account_id"]),
                    asset_layer="l1_app",
                    asset_role="app",
                    external_id=ext_val,
                    payload={"source": "account_source_id"},
                )
                return {"platform": plat, "external_app_id": ext_val, "reused": False}

            create_req = AppCreateRequest(
                package_name=pkg,
                app_name=str(app_entry.get("app_name") or pkg),
                store_url=str(app_entry.get("store_url") or ""),
                domain=str(app_entry.get("domain") or ""),
                icon_url=str(app_entry.get("icon_url") or ""),
                category=str(app_entry.get("store_category") or app_entry.get("category") or "GAME"),
                sub_category=str(app_entry.get("sub_category") or ""),
                coppa=bool(app_entry.get("coppa", False)),
                ccpa=bool(app_entry.get("ccpa", False)),
                mixed_audience=bool(app_entry.get("mixed_audience", False)),
                mediation_platforms=list(meds),
            )
            if self._coordinator is not None and plat in ("topon", "pangle", "bigo", "liftoff"):
                async with self._coordinator.hold_lease(
                    f"acct:{plat}:{acct['account_id']}",
                    owner=self._worker_owner,
                    ttl_seconds=120.0,
                    wait_timeout=60.0,
                ):
                    rcpt = await adapter.create_app(create_req)  # type: ignore[attr-defined]
            else:
                rcpt = await adapter.create_app(create_req)  # type: ignore[attr-defined]
            self._asset_repo.upsert_asset(
                app_id=app_id,
                platform=plat,
                account_id=int(acct["account_id"]),
                asset_layer="l1_app",
                asset_role="app",
                external_id=str(rcpt.external_app_id),
                external_secondary_id=str(rcpt.app_key or rcpt.external_secondary_id or ""),
                status=str(rcpt.status),
                payload={
                    "app_key": str(rcpt.app_key or ""),
                    "raw_status": str(rcpt.raw_status or ""),
                    "external_secondary_id": str(rcpt.external_secondary_id or ""),
                },
            )
            created_out: dict[str, Any] = {
                "platform": plat,
                "external_app_id": str(rcpt.external_app_id),
                "app_key": str(rcpt.app_key or ""),
                "external_secondary_id": str(rcpt.external_secondary_id or ""),
                "status": str(rcpt.status),
            }
            if plat == "admob":
                created_out["admob_app_id"] = str(rcpt.external_app_id)
            return created_out

        async def l2_handler(step: dict[str, Any], _l2: L2PlacementsReady | None) -> dict[str, Any]:
            pkg = str(step["app_package"])
            plat = str(step["platform"])
            app_entry = self._find_app_entry(request, pkg)
            profile_slug = str(app_entry.get("resolved_profile") or "")
            app_row = self._app_repo.get_by_package(pkg)
            assert app_row is not None
            app_id = int(app_row["id"])
            code = str(app_entry.get("internal_code") or pkg.rsplit(".", 1)[-1])

            l2_spec = l2_by_agg.get(plat)
            unit_templates = list(l2_spec.units) if l2_spec is not None else []
            existing_rows = self._assets_for_layer(app_id, plat, "l2_unit")
            existing_by_role = {str(r["asset_role"]): str(r["external_id"]) for r in existing_rows}

            if unit_templates and all(t.role in existing_by_role for t in unit_templates):
                reused_l2: dict[str, Any] = {"platform": plat, "units": existing_by_role, "reused": True}
                if plat == "max":
                    reused_entries: list[tuple[str, str, str]] = []
                    for r in existing_rows:
                        r_payload = self._parse_asset_payload(r)
                        reused_entries.append(
                            (
                                str(r["asset_role"]),
                                str(r_payload.get("name") or r["asset_role"]),
                                str(r["external_id"]),
                            )
                        )
                    reused_l2["copyable_units_block"] = format_max_units_copyable_block(reused_entries)
                return reused_l2
            if not unit_templates and existing_by_role:
                reused_l2 = {"platform": plat, "units": existing_by_role, "reused": True}
                if plat == "max":
                    reused_entries = [
                        (
                            str(r["asset_role"]),
                            str(self._parse_asset_payload(r).get("name") or r["asset_role"]),
                            str(r["external_id"]),
                        )
                        for r in existing_rows
                    ]
                    reused_l2["copyable_units_block"] = format_max_units_copyable_block(reused_entries)
                return reused_l2

            l1_rows = self._assets_for_layer(app_id, plat, "l1_app")
            ext_app_id = str(l1_rows[0]["external_id"]) if l1_rows else pkg
            adapter = self.build_adapter(profile_slug, plat)
            acct = self.resolve_account(profile_slug, plat)

            product_id = str(app_entry.get("product_id") or "")
            if plat == "topon":
                assert isinstance(adapter, TopOnAdapter)
                units_out: dict[str, str] = dict(existing_by_role)
                base_ids: list[str] = []
                # Create regular placements first, then shared placements referencing them.
                ordered = sorted(unit_templates, key=lambda u: (1 if u.is_shared else 0, u.wave))
                for tpl in ordered:
                    if tpl.role in units_out:
                        continue
                    name = tpl.name_template.format(code=code, package=pkg, product_id=product_id)
                    req = PlacementCreateRequest(
                        external_app_id=ext_app_id,
                        package_name=pkg,
                        name=name,
                        ad_format=tpl.ad_format,
                        is_shared=tpl.is_shared,
                        shared_placement_ids=list(base_ids) if tpl.is_shared else [],
                    )
                    rcpt = await adapter.create_placement(req)
                    self._asset_repo.upsert_asset(
                        app_id=app_id,
                        platform="topon",
                        account_id=int(acct["account_id"]),
                        asset_layer="l2_unit",
                        asset_role=tpl.role,
                        external_id=rcpt.external_id,
                        ad_format=tpl.ad_format.value,
                        payload={"is_shared": tpl.is_shared, "name": name},
                    )
                    units_out[tpl.role] = rcpt.external_id
                    if not tpl.is_shared:
                        base_ids.append(rcpt.external_id)
                return {"platform": "topon", "units": units_out}

            if plat == "admob":
                assert isinstance(adapter, AdMobAdapter)
                reqs = [
                    PlacementCreateRequest(
                        external_app_id=ext_app_id,
                        package_name=pkg,
                        name=tpl.name_template.format(code=code, package=pkg, product_id=product_id),
                        ad_format=tpl.ad_format,
                    )
                    for tpl in unit_templates
                ]
                receipts = await adapter.batch_create_google_bidding_units(app_id=ext_app_id, units=reqs)
                units_out = {}
                for tpl, rcpt in zip(unit_templates, receipts, strict=True):
                    self._asset_repo.upsert_asset(
                        app_id=app_id,
                        platform="admob",
                        account_id=int(acct["account_id"]),
                        asset_layer="l2_unit",
                        asset_role=tpl.role,
                        external_id=rcpt.external_id,
                        ad_format=tpl.ad_format.value,
                        payload={"name": rcpt.name},
                    )
                    units_out[tpl.role] = rcpt.external_id
                return {"platform": "admob", "units": units_out}

            if plat == "max":
                assert isinstance(adapter, MaxAdapter)
                reqs = [
                    PlacementCreateRequest(
                        external_app_id=ext_app_id,
                        package_name=pkg,
                        name=tpl.name_template.format(code=code, package=pkg, product_id=product_id),
                        ad_format=tpl.ad_format,
                        template_size=tpl.template_size,
                    )
                    for tpl in unit_templates
                ]
                receipts, disabled_waves = await adapter.create_units_with_api_auto(
                    package_name=pkg,
                    units=reqs,
                )
                rcpt_by_name: dict[str, Any] = {}
                for rcpt in receipts:
                    rcpt_name = str(rcpt.name or "").strip()
                    if not rcpt_name:
                        raise ValidationBlockedError(
                            f"MAX api_auto returned unit receipt without name (external_id={rcpt.external_id!r})"
                        )
                    if rcpt_name in rcpt_by_name:
                        raise ValidationBlockedError(
                            f"MAX api_auto returned duplicate unit name {rcpt_name!r}"
                        )
                    rcpt_by_name[rcpt_name] = rcpt

                matched: list[tuple[Any, Any]] = []
                missing_names: list[str] = []
                for tpl in unit_templates:
                    expected_name = tpl.name_template.format(code=code, package=pkg, product_id=product_id)
                    matched_rcpt = rcpt_by_name.get(expected_name)
                    if matched_rcpt is None:
                        missing_names.append(expected_name)
                        continue
                    matched.append((tpl, matched_rcpt))
                if missing_names:
                    raise ValidationBlockedError(
                        f"MAX api_auto missing expected unit receipt(s): {', '.join(missing_names)}"
                    )

                units_out = {}
                copyable_entries: list[tuple[str, str, str]] = []
                for tpl, matched_rcpt in matched:
                    self._asset_repo.upsert_asset(
                        app_id=app_id,
                        platform="max",
                        account_id=int(acct["account_id"]),
                        asset_layer="l2_unit",
                        asset_role=tpl.role,
                        external_id=matched_rcpt.external_id,
                        ad_format=tpl.ad_format.value,
                        payload={"name": matched_rcpt.name, "template_size": tpl.template_size},
                    )
                    units_out[tpl.role] = matched_rcpt.external_id
                    copyable_entries.append((tpl.role, str(matched_rcpt.name), str(matched_rcpt.external_id)))
                return {
                    "platform": "max",
                    "units": units_out,
                    "api_auto_toggled": disabled_waves,
                    "copyable_units_block": format_max_units_copyable_block(copyable_entries),
                }

            raise ValidationBlockedError(f"Unsupported L2 aggregator {plat!r}")

        async def tools_handler(step: dict[str, Any], _l2: L2PlacementsReady | None) -> dict[str, Any]:
            if branch_delay_s > 0:
                await asyncio.sleep(branch_delay_s)
            if self._tools_client is None:
                raise ValidationBlockedError("ToolsEngineClient is not configured in OrchestratorWiring")

            pkg = str(step["app_package"])
            app_entry = self._find_app_entry(request, pkg)
            profile_slug = str(app_entry.get("resolved_profile") or "")
            app_row = self._app_repo.get_by_package(pkg)
            assert app_row is not None
            app_id = int(app_row["id"])
            all_assets = self._asset_repo.list_for_app(app_id)

            platform_apps: dict[str, PlatformAppInfo] = {}
            l2_units_by_role: dict[str, str] = {}
            shared_unit_ids: list[str] = []
            for a in all_assets:
                aplat = str(a["platform"])
                if a["asset_layer"] == "l1_app" and aplat in AGGREGATOR_PLATFORMS:
                    payload = self._parse_asset_payload(a)
                    platform_apps[aplat] = PlatformAppInfo(
                        platform=AggregatorId(aplat),
                        app_id=str(a["external_id"]),
                        app_key=str(payload.get("app_key") or a["external_secondary_id"] or ""),
                    )
                elif a["asset_layer"] == "l2_unit" and aplat in AGGREGATOR_PLATFORMS:
                    payload = self._parse_asset_payload(a)
                    if payload.get("is_shared"):
                        shared_unit_ids.append(str(a["external_id"]))
                    else:
                        role_key = str(a["asset_role"])
                        if role_key in l2_units_by_role and role_key != f"{aplat}:{role_key}":
                            l2_units_by_role[f"{aplat}:{role_key}"] = str(a["external_id"])
                        else:
                            l2_units_by_role[role_key] = str(a["external_id"])

            max_sdk_key = ""
            if "max" in meds:
                max_acct = self.resolve_account(profile_slug, "max")
                max_sdk_key = str(
                    max_acct["credentials"].get("sdk_key")
                    or (max_acct["credentials"].get("api_credentials") or {}).get("sdk_key")
                    or ""
                )

            l2_full = L2PlacementsReady(
                product_id=str(app_entry.get("product_id") or ""),
                package_name=pkg,
                internal_code=str(app_entry.get("internal_code") or ""),
                mediation_platforms=[AggregatorId(m) for m in meds if m in AGGREGATOR_PLATFORMS],
                platform_apps=platform_apps,
                l2_units_by_role=l2_units_by_role,
                market_platforms=list(app_entry.get("market_platforms") or []),
            )

            tools_specs = list(resolved_bundle.tools_specs) if resolved_bundle is not None else []
            markets = list(app_entry.get("market_platforms") or [""])
            saved_ids: list[str] = []
            confirmed_remote_set = set(confirmed_remote_ids)
            existing_remote_configs: list[dict[str, Any]] | None = None
            if confirmed_remote_set and l2_full.product_id:
                existing_remote_configs = await self._tools_client.list_ad_configs_for_app(l2_full.product_id)

            for tspec in tools_specs:
                cfg_ver = int(tspec.config_version)
                # V5 paid markets create both rule_id=68 (new) and rule_id=None (old); organic creates rule_id=None.
                combos: list[tuple[str, int | None]] = []
                if cfg_ver == 5 and "max" in meds:
                    for m in markets:
                        if m in ("", "organic"):
                            combos.append(("", None))
                        else:
                            combos.append((m, 68))
                            combos.append((m, None))
                else:
                    for m in markets:
                        combos.append((m, None))

                for market, rule_id in combos:
                    is_organic_row = market == ""
                    override_organic_31000003 = request.get("organic_only_31000003")
                    effective_organic_only_31000003 = (
                        bool(override_organic_31000003)
                        if override_organic_31000003 is not None
                        else bool(tspec.organic_only_31000003)
                    )
                    cards: list[ToolsSpaceCard] = []
                    for raw_card in tspec.cards:
                        raw_space_ids = [str(s) for s in raw_card["space_ids"]]
                        if (
                            is_organic_row
                            and effective_organic_only_31000003
                            and str(raw_card["primary_space_id"]) != "31000003"
                            and "31000003" not in raw_space_ids
                        ):
                            continue
                        raw_rids = list(raw_card.get("rid_roles") or [])
                        resolved_rids: list[dict[str, Any]] = []
                        for rr in raw_rids:
                            if is_organic_row and rr.get("organic") is False:
                                continue
                            role = str(rr["role"])
                            aud = rr.get("audience")
                            if cfg_ver == 5 and "max" in meds and aud in ("new", "old"):
                                if rule_id == 68 and aud != "new":
                                    continue
                                if rule_id is None and aud != "old":
                                    continue
                            unit_id = l2_units_by_role.get(role) or l2_units_by_role.get(
                                f"{rr.get('platform', '')}:{role}"
                            )
                            if not unit_id:
                                continue
                            rid_obj: dict[str, Any] = {"rid_id": unit_id}
                            if len(meds) > 1 and rr.get("platform"):
                                rid_obj["platform"] = str(rr["platform"])
                            if rr.get("ad_type"):
                                rid_obj["ad_type"] = str(rr["ad_type"])
                            resolved_rids.append(rid_obj)
                        if not resolved_rids:
                            continue
                        cards.append(
                            ToolsSpaceCard(
                                primary_space_id=str(raw_card["primary_space_id"]),
                                space_ids=[str(s) for s in raw_card["space_ids"]],
                                ad_type=str(raw_card["ad_type"]),
                                rids=resolved_rids,
                                extras=dict(raw_card.get("extras") or {}),
                            )
                        )
                    req = ToolsCompileRequest(
                        l2=l2_full,
                        config_version=cfg_ver,
                        market_platform=market,
                        cha=tspec.cha,
                        rule_id=rule_id,
                        cards=cards,
                        max_sdk_key=max_sdk_key,
                        shared_unit_ids=shared_unit_ids,
                        exempt_organic_splash_product_ids=list(
                            self._config.tools_engine.exempt_organic_splash_product_ids
                        ),
                    )
                    if confirmed_remote_set and existing_remote_configs is not None:
                        preview_payload, _ = self._tools_client.compile(req)
                        target_tuple = config_identity_tuple(preview_payload)
                        matched_remote_id = next(
                            (
                                str(row.get("id"))
                                for row in existing_remote_configs
                                if config_identity_tuple(row) == target_tuple
                                and str(row.get("id") or "") in confirmed_remote_set
                            ),
                            None,
                        )
                        if matched_remote_id:
                            req = req.model_copy(
                                update={
                                    "remote_id": matched_remote_id,
                                    "confirmed_update_remote_ids": list(confirmed_remote_ids),
                                }
                            )
                    res = await self._tools_client.save_or_update(
                        req,
                        existing_configs=existing_remote_configs,
                    )
                    remote_id = str(res["remote_config_id"])
                    saved_ids.append(remote_id)
                    with self._db.transaction() as conn:
                        now = utc_now_iso()
                        med_json = json.dumps(meds, ensure_ascii=False)
                        mon_plat = meds[0] if meds else ""
                        verify_url = str(res.get("verify_url") or "")
                        existing_tc = conn.execute(
                            """
                            SELECT id FROM tools_configs
                            WHERE app_id = ? AND config_version = ? AND cha = ? AND sub_id = ''
                              AND market_platform = ? AND monetize_platform = ?
                              AND COALESCE(rule_id, -1) = COALESCE(?, -1);
                            """,
                            (app_id, cfg_ver, tspec.cha, market, mon_plat, rule_id),
                        ).fetchone()
                        if existing_tc is None:
                            conn.execute(
                                """
                                INSERT INTO tools_configs
                                    (app_id, config_version, cha, sub_id, market_platform, monetize_platform, mediation_platforms_json, rule_id, remote_config_id, verify_url, payload_hash, status, updated_at)
                                VALUES (?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, 'saved', ?);
                                """,
                                (
                                    app_id,
                                    cfg_ver,
                                    tspec.cha,
                                    market,
                                    mon_plat,
                                    med_json,
                                    rule_id,
                                    remote_id,
                                    verify_url,
                                    str(res["payload_hash"]),
                                    now,
                                ),
                            )
                        else:
                            conn.execute(
                                """
                                UPDATE tools_configs
                                SET remote_config_id = ?, verify_url = ?, payload_hash = ?, status = 'saved', updated_at = ?
                                WHERE id = ?;
                                """,
                                (remote_id, verify_url, str(res["payload_hash"]), now, int(existing_tc["id"])),
                            )

            return {"platform": "tools_engine", "saved_count": len(saved_ids), "remote_ids": saved_ids}

        async def l3_handler(step: dict[str, Any], l2_contract: L2PlacementsReady | None) -> dict[str, Any]:
            if branch_delay_s > 0:
                await asyncio.sleep(branch_delay_s)

            pkg = str(step["app_package"])
            plat = str(step["platform"])
            app_entry = self._find_app_entry(request, pkg)
            profile_slug = str(app_entry.get("resolved_profile") or "")
            app_row = self._app_repo.get_by_package(pkg)
            assert app_row is not None
            app_id = int(app_row["id"])
            code = str(app_entry.get("internal_code") or pkg.rsplit(".", 1)[-1])
            adapter = self.build_adapter(profile_slug, plat)
            acct = self.resolve_account(profile_slug, plat)

            # -------- Branch B1: Ad Network L3 placement creation --------
            if plat not in AGGREGATOR_PLATFORMS or plat not in meds:
                l1_rows = self._assets_for_layer(app_id, plat, "l1_app")
                if not l1_rows:
                    raise ExternalBlockerError(
                        ExternalBlockerKind.BROWSER_MANUAL_REQUIRED,
                        f"{plat} L1 app is not created yet; complete L1 and resume the same plan",
                        platform=plat,
                        account_id=int(acct["account_id"]),
                    )
                ext_app_id = str(l1_rows[0]["external_id"])
                # Unity placement creation uses app UUID stored in external_secondary_id.
                if plat == "unity" and l1_rows and l1_rows[0]["external_secondary_id"]:
                    ext_app_id = str(l1_rows[0]["external_secondary_id"])
                sources = (
                    [s for s in resolved_bundle.sources if s.network_platform == plat]
                    if resolved_bundle is not None
                    else []
                )
                created_units: list[str] = []
                existing_l3 = {
                    str(a["asset_role"]): a
                    for a in self._assets_for_layer(app_id, plat, "l3_source")
                }
                if plat == "admob":
                    # AdMob Google Bidding units are created manually and imported via `aumo admob import-units`.
                    missing_roles: list[str] = []
                    for src in sources:
                        for i in range(max(1, src.count)):
                            role_key = f"{src.placement_role}:{i}"
                            existing_row = existing_l3.get(role_key)
                            if existing_row is not None and str(existing_row.get("external_id") or "").strip():
                                created_units.append(str(existing_row["external_id"]))
                            else:
                                missing_roles.append(src.placement_role)
                    if missing_roles:
                        raise ExternalBlockerError(
                            ExternalBlockerKind.ADMOB_MANUAL_UNITS,
                            f"AdMob Google Bidding units missing for roles {missing_roles}; create in AdMob and run `aumo admob import-units`",
                            platform="admob",
                            account_id=int(acct["account_id"]),
                            details={"missing_roles": missing_roles},
                        )
                    return {"platform": "admob", "created_units": created_units, "count": len(created_units), "reused": True}
                # Lookup format from L2 unit templates
                fmt_by_role: dict[str, AdFormat] = {}
                for l2_spec in l2_by_agg.values():
                    for u in l2_spec.units:
                        fmt_by_role[u.role] = u.ad_format

                pangle_pending: list[tuple[str, PlacementCreateRequest, float | None]] = []
                for src in sources:
                    ad_fmt = fmt_by_role.get(src.placement_role, AdFormat.REWARDED)
                    # Cross-network mix_format: Unity has no native app_open API slot,
                    # so splash-mix-interstitial creates an interstitial unit on Unity.
                    if plat == "unity" and ad_fmt == AdFormat.APP_OPEN and src.mix_format == MixFormat.SPLASH_MIX_INTERSTITIAL:
                        ad_fmt = AdFormat.INTERSTITIAL
                    for i in range(max(1, src.count)):
                        role_key = f"{src.placement_role}:{i}"
                        existing_row = existing_l3.get(role_key)
                        if existing_row is not None and str(existing_row.get("external_id") or "").strip():
                            created_units.append(str(existing_row["external_id"]))
                            continue
                        # Per B6: MAX third-party names omit product_id (`GP_applovin_<suffix>_0`).
                        if "max" in meds:
                            role_suffix = {"inter_old": "int_old", "inter_new": "int_new"}.get(
                                src.placement_role, src.placement_role
                            )
                            name = (
                                f"GP_applovin_{role_suffix}_0"
                                if max(1, src.count) == 1
                                else f"GP_applovin_{role_suffix}_{i + 1}"
                            )
                        else:
                            name = f"{code}_{src.placement_role}_{plat}_{i + 1}"
                        floor = (
                            src.floors_usd[i]
                            if (not src.bidding and i < len(src.floors_usd))
                            else None
                        )
                        req = PlacementCreateRequest(
                            external_app_id=ext_app_id,
                            package_name=pkg,
                            name=name,
                            ad_format=ad_fmt,
                            mix_format=src.mix_format,
                            bidding=src.bidding,
                            floor_usd=floor,
                            render_type=1,
                        )
                        if plat == "pangle":
                            pangle_pending.append((role_key, req, floor))
                            continue
                        rcpt = await adapter.create_placement(req)  # type: ignore[attr-defined]
                        self._asset_repo.upsert_asset(
                            app_id=app_id,
                            platform=plat,
                            account_id=int(acct["account_id"]),
                            asset_layer="l3_source",
                            asset_role=role_key,
                            external_id=rcpt.external_id,
                            external_secondary_id=str(rcpt.external_secondary_id or ""),
                            ad_format=ad_fmt.value,
                            mix_format=src.mix_format.value,
                            payload={"name": name, "bidding": src.bidding, "floor_usd": floor},
                        )
                        created_units.append(rcpt.external_id)

                if plat == "pangle" and pangle_pending:
                    assert isinstance(adapter, PangleAdapter)
                    if len(pangle_pending) == 1:
                        role_key, req, floor = pangle_pending[0]
                        rcpt = await adapter.create_placement(req)
                        self._asset_repo.upsert_asset(
                            app_id=app_id,
                            platform=plat,
                            account_id=int(acct["account_id"]),
                            asset_layer="l3_source",
                            asset_role=role_key,
                            external_id=rcpt.external_id,
                            external_secondary_id=str(rcpt.external_secondary_id or ""),
                            ad_format=req.ad_format.value,
                            mix_format=req.mix_format.value,
                            payload={"name": req.name, "bidding": req.bidding, "floor_usd": floor},
                        )
                        created_units.append(rcpt.external_id)
                    else:
                        item_by_name = {req.name: (rk, req, flr) for rk, req, flr in pangle_pending}
                        try:
                            batch_receipts = await adapter.create_placements_batch(
                                [req for _, req, _ in pangle_pending]
                            )
                        except AumoError as exc:
                            partial_created = (
                                exc.details.get("created") if isinstance(exc.details, dict) else None
                            )
                            if isinstance(partial_created, list):
                                for item in partial_created:
                                    if not isinstance(item, dict):
                                        continue
                                    p_ext_id = str(item.get("external_id") or "").strip()
                                    p_name = str(item.get("name") or "").strip()
                                    matched = item_by_name.get(p_name)
                                    if not p_ext_id or matched is None:
                                        continue
                                    m_rk, m_req, m_flr = matched
                                    self._asset_repo.upsert_asset(
                                        app_id=app_id,
                                        platform=plat,
                                        account_id=int(acct["account_id"]),
                                        asset_layer="l3_source",
                                        asset_role=m_rk,
                                        external_id=p_ext_id,
                                        external_secondary_id=str(item.get("external_secondary_id") or ""),
                                        ad_format=m_req.ad_format.value,
                                        mix_format=m_req.mix_format.value,
                                        payload={"name": m_req.name, "bidding": m_req.bidding, "floor_usd": m_flr},
                                    )
                            raise
                        for (role_key, req, floor), rcpt in zip(pangle_pending, batch_receipts, strict=True):
                            self._asset_repo.upsert_asset(
                                app_id=app_id,
                                platform=plat,
                                account_id=int(acct["account_id"]),
                                asset_layer="l3_source",
                                asset_role=role_key,
                                external_id=rcpt.external_id,
                                external_secondary_id=str(rcpt.external_secondary_id or ""),
                                ad_format=req.ad_format.value,
                                mix_format=req.mix_format.value,
                                payload={"name": req.name, "bidding": req.bidding, "floor_usd": floor},
                            )
                            created_units.append(rcpt.external_id)
                if created_units and l1_rows and str(l1_rows[0].get("status") or "") == "pending_review":
                    l1_row = l1_rows[0]
                    l1_payload = self._parse_asset_payload(l1_row)
                    l1_payload["raw_status"] = "2"
                    self._asset_repo.upsert_asset(
                        app_id=app_id,
                        platform=plat,
                        account_id=int(l1_row.get("account_id") or acct["account_id"]),
                        asset_layer="l1_app",
                        asset_role=str(l1_row.get("asset_role") or "app"),
                        external_id=str(l1_row["external_id"]),
                        external_secondary_id=str(l1_row.get("external_secondary_id") or ""),
                        ad_format=str(l1_row.get("ad_format") or ""),
                        mix_format=str(l1_row.get("mix_format") or ""),
                        status="active",
                        payload=l1_payload,
                    )
                return {"platform": plat, "created_units": created_units, "count": len(created_units)}

            # -------- Branch B2: Aggregator L3 bindings / groups / sources --------
            all_assets = self._asset_repo.list_for_app(app_id)
            l1_by_plat = {str(a["platform"]): a for a in all_assets if a["asset_layer"] == "l1_app"}
            l2_by_plat_role = {
                (str(a["platform"]), str(a["asset_role"])): str(a["external_id"])
                for a in all_assets
                if a["asset_layer"] == "l2_unit"
            }
            l3_by_plat_role: dict[tuple[str, str], list[dict[str, Any]]] = {}
            for a in all_assets:
                if a["asset_layer"] == "l3_source":
                    base_role = str(a["asset_role"]).split(":", 1)[0]
                    l3_by_plat_role.setdefault((str(a["platform"]), base_role), []).append(a)

            if plat == "topon":
                assert isinstance(adapter, TopOnAdapter)
                topon_app_id = str(l1_by_plat["topon"]["external_id"])
                bound_nets: list[str] = []
                for net in nets:
                    if net not in l1_by_plat:
                        continue
                    net_acct = self.resolve_account(profile_slug, net)
                    net_l1 = l1_by_plat[net]
                    nw_firm_id = _DEFAULT_NW_FIRM_IDS.get(net, 0)
                    bind_creds = {
                        **net_acct["credentials"],
                        "app_id": str(net_l1["external_id"]),
                        "app_key": str(net_l1["external_secondary_id"] or ""),
                        "game_id": str(net_l1["external_id"]),
                        "application_id": str(net_l1["external_secondary_id"] or ""),
                        "source_id": str(net_acct["external_account_id"] or net_l1["external_id"]),
                        "app_token": str(
                            net_acct["credentials"].get("app_token")
                            or net_acct["credentials"].get("app_key")
                            or ""
                        ),
                    }
                    await adapter.bind_network_app(
                        BindingRequest(
                            external_app_id=topon_app_id,
                            network_platform=net,
                            nw_firm_id=nw_firm_id,
                            credentials=bind_creds,
                        )
                    )
                    bound_nets.append(net)

                # Traffic groups on primary placement
                seg_ids: list[str] = []
                primary_pid = next(
                    (uid for (p, _), uid in l2_by_plat_role.items() if p == "topon"),
                    "",
                )
                if resolved_bundle is not None and primary_pid and resolved_bundle.traffic_groups:
                    for grp in resolved_bundle.traffic_groups:
                        rules: list[TrafficGroupRule] = []
                        if grp.countries:
                            rules.append(
                                TrafficGroupRule(
                                    rule_type=0,
                                    rule_op=1 if grp.exclude_countries else 0,
                                    values=list(grp.countries),
                                )
                            )
                        if grp.install_age_op is not None and grp.install_age_hours is not None:
                            rules.append(
                                TrafficGroupRule(
                                    rule_type=20,
                                    rule_op=grp.install_age_op,
                                    values=grp.install_age_hours,
                                )
                            )
                        s_rcpt = await adapter.create_segment(
                            primary_pid,
                            TrafficGroupSpec(name=grp.name, priority=grp.priority, rules=rules),
                        )
                        seg_ids.append(s_rcpt.segment_id)
                    await adapter.order_segments(primary_pid, seg_ids)

                # Ad sources
                source_specs: list[SourceSpec] = []
                if resolved_bundle is not None:
                    for src in resolved_bundle.sources:
                        if nets and src.network_platform not in nets:
                            continue
                        pid = l2_by_plat_role.get(("topon", src.placement_role))
                        if not pid:
                            continue
                        net_units = l3_by_plat_role.get((src.network_platform, src.placement_role)) or []
                        for idx, nu in enumerate(net_units):
                            flr = (
                                src.floors_usd[idx]
                                if (not src.bidding and idx < len(src.floors_usd))
                                else None
                            )
                            source_specs.append(
                                SourceSpec(
                                    placement_id=pid,
                                    nw_firm_id=int(src.nw_firm_id or _DEFAULT_NW_FIRM_IDS.get(src.network_platform, 0)),
                                    unit_name=f"{src.network_platform}_{src.placement_role}_{idx + 1}",
                                    header_bidding_switch=5 if src.bidding else 1,
                                    setup_sw=src.setup_sw,
                                    floor_usd=flr,
                                    mix_format=src.mix_format,
                                    remote_unit={"unit_id": str(nu["external_id"])},
                                )
                            )
                created_sources = await adapter.create_sources(source_specs) if source_specs else []
                return {
                    "platform": "topon",
                    "bound_networks": bound_nets,
                    "segments_created": len(seg_ids),
                    "sources_created": len(created_sources),
                }

            if plat == "admob":
                assert isinstance(adapter, AdMobAdapter)
                mg_id = str(app_entry.get("admob_mediation_group_id") or f"mg-{app_id}")
                patches: list[MediationLinePatch] = []
                if resolved_bundle is not None:
                    for src in resolved_bundle.sources:
                        for idx, _nu in enumerate(l3_by_plat_role.get((src.network_platform, src.placement_role)) or []):
                            patches.append(
                                MediationLinePatch(
                                    action="add",
                                    line_key=f"{src.network_platform}_{src.placement_role}_{idx + 1}",
                                    ad_source_id=f"src-{src.network_platform}",
                                    display_name=f"{src.network_platform} {src.placement_role}",
                                    cpm_mode="LIVE" if src.bidding else "MANUAL",
                                    cpm_usd=None if src.bidding else (src.floors_usd[idx] if idx < len(src.floors_usd) else None),
                                )
                            )
                if patches:
                    await adapter.patch_mediation_group(
                        MediationGroupPatchRequest(mediation_group_id=mg_id, lines=patches)
                    )
                return {"platform": "admob", "mediation_group_id": mg_id, "lines_patched": len(patches)}

            if plat == "max":
                assert isinstance(adapter, MaxAdapter)
                bindings: list[MaxNetworkBindingSpec] = []
                if resolved_bundle is not None:
                    for src in resolved_bundle.sources:
                        if nets and src.network_platform not in nets:
                            continue
                        unit_id = l2_by_plat_role.get(("max", src.placement_role))
                        if not unit_id:
                            continue
                        net_plat = src.network_platform
                        if net_plat not in l1_by_plat:
                            continue
                        net_l1 = l1_by_plat[net_plat]
                        net_acct = self.resolve_account(profile_slug, net_plat)
                        net_key = _FORMAT_TO_MAX_KEY_SUFFIX.get(net_plat, f"{net_plat.upper()}_BIDDING")
                        if net_plat == "dt_exchange":
                            net_key = "FYBER_BIDDING" if src.bidding else "FYBER_NETWORK"
                        elif net_plat == "mintegral" and src.placement_role == "native" and src.bidding:
                            net_key = "MINTEGRAL_NATIVE_BIDDING"
                        elif net_plat == "pangle" and src.placement_role == "native" and src.bidding:
                            net_key = "TIKTOK_NATIVE_BIDDING"
                        for idx, nu in enumerate(l3_by_plat_role.get((net_plat, src.placement_role)) or []):
                            app_id_val = str(net_l1["external_id"])
                            app_key_val = ""
                            extra_params: dict[str, Any] = {}
                            if net_plat == "admob":
                                if not (app_id_val.startswith("ca-app-pub-") and "~" in app_id_val):
                                    raise ValidationBlockedError(
                                        f"MAX AdMob binding requires full ca-app-pub-...~... app_id, got {app_id_val!r}"
                                    )
                                net_unit_id_val = str(nu["external_id"]).strip()
                                if not (net_unit_id_val.startswith("ca-app-pub-") and "/" in net_unit_id_val):
                                    raise ValidationBlockedError(
                                        f"MAX AdMob binding requires full ca-app-pub-.../... unit_id, got {net_unit_id_val!r}"
                                    )
                            elif net_plat == "mintegral":
                                app_key_val = str(
                                    net_acct["credentials"].get("app_key")
                                    or net_l1.get("external_secondary_id")
                                    or net_acct["credentials"].get("skey")
                                    or ""
                                )
                                extra_params["ad_network_optional_placement_id"] = str(nu["external_id"])
                                net_unit_id_val = str(nu["external_secondary_id"] or "").strip()
                                if not net_unit_id_val:
                                    raise ValidationBlockedError(
                                        f"MAX Mintegral binding requires unit_id in external_secondary_id "
                                        f"(role={src.placement_role!r}, placement_id={nu['external_id']!r})"
                                    )
                            elif net_plat == "bidmachine":
                                app_id_val = str(net_acct["metadata"].get("max_source_uuid") or app_id_val)
                                net_unit_id_val = str(nu["external_id"])
                            else:
                                # Unity (placement name), Liftoff (referenceID), DT Exchange (placementId),
                                # BIGO (slotCode), Pangle (ad_slot_id) all store MAX's ad_network_ad_unit_id in external_id.
                                net_unit_id_val = str(nu["external_id"])
                            bf_specs: list[MaxBidFloorSpec] = []
                            cpm_val: float | None = None
                            if not src.bidding and idx < len(src.floors_usd) and src.floors_usd[idx] is not None:
                                cpm_val = float(src.floors_usd[idx] or 0.0)
                                bf_specs.append(
                                    MaxBidFloorSpec(
                                        name=f"floor_{cpm_val}",
                                        cpm=cpm_val,
                                        countries=MaxCountryTargeting(type="INCLUDE", values=["US"]),
                                    )
                                )
                            bindings.append(
                                MaxNetworkBindingSpec(
                                    ad_unit_id=unit_id,
                                    audience_role=src.placement_role,
                                    network_key=net_key,
                                    ad_network_app_id=app_id_val,
                                    ad_network_ad_unit_id=net_unit_id_val,
                                    ad_network_app_key=app_key_val,
                                    cpm=cpm_val,
                                    bid_floors=bf_specs,
                                    extra_parameters=extra_params,
                                )
                            )
                res = await adapter.bind_network_sources(bindings) if bindings else {"updated_units": [], "fallback_errors": []}
                return {"platform": "max", **res, "bindings_sent": len(bindings)}

            raise ValidationBlockedError(f"Unsupported L3 platform {plat!r}")

        async def reconcile_handler(step: dict[str, Any], _l2: L2PlacementsReady | None) -> dict[str, Any]:
            pkg = str(step["app_package"])
            plat = str(step["platform"])
            app_entry = self._find_app_entry(request, pkg)
            if plat == "tools_engine" and self._tools_client is not None:
                product_id = str(app_entry.get("product_id") or "")
                remote_configs = await self._tools_client.list_ad_configs_for_app(product_id)
                if remote_configs:
                    return {"found": True, "remote_count": len(remote_configs)}
            return {"found": False}

        return ExecutionHooks(
            l1_handler=l1_handler,
            l2_handler=l2_handler,
            tools_handler=tools_handler,
            l3_handler=l3_handler,
            reconcile_handler=reconcile_handler,
            on_step_complete=on_step_complete,
        )
