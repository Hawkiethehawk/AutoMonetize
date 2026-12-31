"""AdMob network-role adapter (backed by shared `aumo.platforms.admob_common`)."""

from __future__ import annotations

from typing import Any

from aumo.core.errors import ExternalBlockerError, ExternalBlockerKind
from aumo.core.models import AdFormat, AuthTier
from aumo.platforms.admob_common import (
    ADMOB_API_BASE,
    classify_admob_http_error,
    enforce_publisher_consistency,
    refresh_oauth_token,
    validate_publisher_id,
)
from aumo.platforms.base import (
    AdapterContext,
    AppCreateRequest,
    AppReceipt,
    BaseNetworkAdapter,
    PlatformCapabilities,
)


class AdMobSourceAdapter(BaseNetworkAdapter):
    """AdMob operating in the ad-network role under TopOn or MAX mediation."""

    capabilities = PlatformCapabilities(
        platform="admob_source",
        role="network",
        auth_tier=AuthTier.TIER_1_API_TOKEN_REFRESH,
        supported_formats=[
            AdFormat.APP_OPEN,
            AdFormat.BANNER,
            AdFormat.INTERSTITIAL,
            AdFormat.NATIVE,
            AdFormat.REWARDED,
        ],
        supports_app_create=True,
        supports_app_update=False,
        supports_placement_delete=False,
        supports_placement_toggle=False,
        supports_waterfall_floors=True,
    )

    def __init__(self, ctx: AdapterContext, *, publisher_id: str) -> None:
        super().__init__(ctx)
        self.publisher_id = validate_publisher_id(publisher_id)

    async def create_app(self, req: AppCreateRequest) -> AppReceipt:
        self._require_write("create_app")
        await self._pace()
        client, owns = self._client()
        try:
            async def _op(sess: Any) -> AppReceipt:
                tok = sess.token if sess else ""
                resp = await client.post(
                    f"{ADMOB_API_BASE}/v1beta/accounts/{self.publisher_id}/apps",
                    headers={"Authorization": f"Bearer {tok}"},
                    json={
                        "platform": "ANDROID",
                        "linkedAppInfo": {
                            "appStoreId": req.package_name,
                            "androidAppStores": ["GOOGLE_PLAY_APP_STORE"],
                        },
                    },
                )
                if resp.status_code >= 400:
                    raise classify_admob_http_error(
                        resp, publisher_id=self.publisher_id, context="source_create_app"
                    )
                data = resp.json()
                return AppReceipt(
                    platform="admob_source",
                    package_name=req.package_name,
                    external_app_id=str(data.get("appId") or ""),
                    raw_status=str(data.get("appApprovalState") or "IN_REVIEW"),
                )

            return await self.ctx.auth.execute(
                platform="admob",
                account_id=self.ctx.account_id,
                tier=AuthTier.TIER_1_API_TOKEN_REFRESH,
                operation=_op,
                mutating=True,
                refresh_fn=lambda: refresh_oauth_token(client, self.ctx.credentials),
            )
        finally:
            if owns:
                await client.aclose()

    def accept_operator_reported_units(
        self,
        *,
        app_id: str,
        role_to_unit_id: dict[str, str],
    ) -> dict[str, str]:
        """Validate & accept user-pasted Google Bidding unit IDs without calling AdMob API."""
        enforce_publisher_consistency(app_id, list(role_to_unit_id.values()))
        if not role_to_unit_id:
            raise ExternalBlockerError(
                ExternalBlockerKind.ADMOB_MANUAL_UNITS,
                "Manual AdMob unit table is empty",
                platform="admob_source",
            )
        return dict(role_to_unit_id)
