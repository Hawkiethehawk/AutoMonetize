"""Externalized configuration loading for AuMo v2 (zero hardcoded business data)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class WritePolicyConfig(BaseModel):
    """Global safety switches governing external platform writes."""

    enabled: bool = False
    require_diff_for_modify: bool = True
    ban_sub_dime_waterfall_floor: bool = True
    force_new_source_enabled: bool = True


class FeishuDemandTableConfig(BaseModel):
    """Read-only Feishu Bitable demand table descriptor."""

    app_token: str = ""
    table_id: str = ""
    view_id: str = ""


class FeishuConfig(BaseModel):
    """Read-only Feishu integration config (no write operations exist in AuMo v2)."""

    base_url: str = ""
    app_id_env: str = "FEISHU_APP_ID"
    app_secret_env: str = "FEISHU_APP_SECRET"
    demand_tables: dict[str, FeishuDemandTableConfig] = Field(default_factory=dict)


class ToolsEngineConfig(BaseModel):
    """External Tools Engine endpoint configuration."""

    api_base_url: str = ""
    config_base_url: str = ""
    verify_base_url: str = ""
    exempt_organic_splash_product_ids: list[str] = Field(default_factory=list)
    session_file: str = "./data/tools-engine-session.enc"


class MonetyConfig(BaseModel):
    """Configuration for linking the monetization analytics database."""

    analytics_db_path: str = "./data/monety/analytics.db"
    monitors_dir: str = ""
    default_adx_scope: str = "exclude_adx"


class RateLimitConfig(BaseModel):
    """Per-platform rate limit parameters."""

    requests_per_minute: int = 30
    min_interval_seconds: float = 0.5


class PlatformPoliciesConfig(BaseModel):
    """Configurable platform-level safety and channel policy toggles."""

    admob_allow_browser: bool = False
    bigo_allow_api_app_create: bool = False
    pangle_l2_mode: str = "browser"
    disabled_platforms: list[str] = Field(default_factory=lambda: ["meta", "moloco"])


class ExternalYamlConfig(BaseModel):
    """Structured representation of `config/aumo.yaml`."""

    instance_name: str = "aumo"
    default_regular_game_profile: str = ""
    write_policy: WritePolicyConfig = Field(default_factory=WritePolicyConfig)
    feishu: FeishuConfig = Field(default_factory=FeishuConfig)
    tools_engine: ToolsEngineConfig = Field(default_factory=ToolsEngineConfig)
    monety: MonetyConfig = Field(default_factory=MonetyConfig)
    rate_limits: dict[str, RateLimitConfig] = Field(default_factory=dict)
    platform_policies: PlatformPoliciesConfig = Field(default_factory=PlatformPoliciesConfig)

    def get_rate_limit(self, platform: str) -> RateLimitConfig:
        """Return rate limit configuration for a platform, falling back to `default`."""
        return self.rate_limits.get(platform) or self.rate_limits.get("default") or RateLimitConfig()


class AumoSettings(BaseSettings):
    """Runtime settings sourced from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_prefix="AUMO_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    data_dir: Path = Field(default=Path("./data"))
    config_dir: Path = Field(default=Path("./config"))
    key_backend: str = Field(default="keyring")  # "keyring" or "env"
    master_key: str = Field(default="")
    write_enabled: bool | None = Field(default=None)
    http_proxy: str = Field(default="")
    no_proxy: str = Field(default="127.0.0.1,localhost")
    host: str = Field(default="127.0.0.1")
    port: int = Field(default=8000)
    api_token: str = Field(default="")
    cors_origins: str = Field(default="")

    @property
    def db_path(self) -> Path:
        """Path to the clean-room 12-table SQLite database."""
        return self.data_dir / "aumo.db"

    def load_external_config(self) -> ExternalYamlConfig:
        """Load `aumo.yaml` from `config_dir` if present; otherwise return safe defaults."""
        yaml_path = self.config_dir / "aumo.yaml"
        if not yaml_path.exists():
            cfg = ExternalYamlConfig()
        else:
            raw: Any = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
            if not isinstance(raw, dict):
                raise ValueError(f"Expected YAML mapping in {yaml_path}")
            cfg = ExternalYamlConfig.model_validate(raw)
        if self.write_enabled is not None:
            cfg.write_policy.enabled = bool(self.write_enabled)
        return cfg

    def load_profiles_yaml(self) -> list[dict[str, Any]]:
        """Load raw profile definitions from `config_dir/profiles.yaml` if present."""
        yaml_path = self.config_dir / "profiles.yaml"
        if not yaml_path.exists():
            return []
        raw: Any = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise ValueError(f"Expected YAML mapping in {yaml_path}")
        profiles = raw.get("profiles") or []
        if not isinstance(profiles, list):
            raise ValueError(f"Expected list under 'profiles' in {yaml_path}")
        return [p for p in profiles if isinstance(p, dict)]

    def effective_proxies(self) -> dict[str, str] | None:
        """Build httpx-compatible proxy mapping respecting `no_proxy`."""
        proxy = self.http_proxy or os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY") or ""
        if not proxy:
            return None
        return {"http://": proxy, "https://": proxy}
