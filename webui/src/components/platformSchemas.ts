export interface PlatformMeta {
  key: string;
  label: string;
  role: "aggregator" | "network" | "both";
}

export type AuthCapability = "API" | "OAuth" | "浏览器";

export const PLATFORM_LIST: PlatformMeta[] = [
  { key: "max", label: "AppLovin MAX", role: "aggregator" },
  { key: "topon", label: "TopOn", role: "aggregator" },
  { key: "admob", label: "Google AdMob", role: "both" },
  { key: "mintegral", label: "Mintegral", role: "network" },
  { key: "pangle", label: "Pangle", role: "network" },
  { key: "bigo", label: "BIGO Ads", role: "network" },
  { key: "liftoff", label: "Liftoff (Vungle)", role: "network" },
  { key: "bidmachine", label: "BidMachine", role: "network" },
  { key: "dt_exchange", label: "DT Exchange (Fyber)", role: "network" },
  { key: "unity", label: "Unity Ads", role: "network" },
  { key: "kwai", label: "Kwai", role: "network" },
];

export const PLATFORM_LABELS: Record<string, string> = Object.fromEntries(
  PLATFORM_LIST.map((p) => [p.key, p.label]),
);

const API_SECRET_KINDS = new Set(["api_key", "sdk_key", "report_key", "app_key"]);
const OAUTH_SECRET_KINDS = new Set(["oauth_token"]);
const BROWSER_SECRET_KINDS = new Set(["login_password", "browser_session"]);

export function deriveCapabilities(
  secrets: { secret_kind: string }[],
): AuthCapability[] {
  const caps: AuthCapability[] = [];
  const kinds = new Set(secrets.map((s) => s.secret_kind));
  if ([...kinds].some((k) => API_SECRET_KINDS.has(k))) caps.push("API");
  if ([...kinds].some((k) => OAUTH_SECRET_KINDS.has(k))) caps.push("OAuth");
  if ([...kinds].some((k) => BROWSER_SECRET_KINDS.has(k))) caps.push("浏览器");
  return caps;
}

export function deriveDbAuthMode(secretKinds: Iterable<string>): string {
  const caps = deriveCapabilities(
    Array.from(secretKinds, (secret_kind) => ({ secret_kind })),
  );
  if (caps.length === 0) return "api";
  if (caps.length > 1) return "hybrid";
  if (caps[0] === "OAuth") return "oauth";
  if (caps[0] === "浏览器") return "browser";
  return "api";
}

export interface SecretFieldDef {
  key: string;
  aliases?: string[];
  label: string;
  placeholder: string;
  sensitive?: boolean;
  hint?: string;
}

export interface SecretGroupDef {
  secretKind: string;
  title: string;
  description: string;
  fields: SecretFieldDef[];
}

export const PLATFORM_SECRET_GROUPS: Record<string, SecretGroupDef[]> = {
  max: [
    {
      secretKind: "api_key",
      title: "Management API Key",
      description: "用于创建/查询广告单元与绑定三方竞价网络。",
      fields: [
        { key: "value", aliases: ["api_key"], label: "Management API Key", placeholder: "粘贴 MAX Management API Key", sensitive: true },
      ],
    },
    {
      secretKind: "sdk_key",
      title: "SDK Key",
      description: "用于客户端集成与 Tools Engine 下发（可选）。",
      fields: [
        { key: "value", aliases: ["sdk_key"], label: "SDK Key", placeholder: "粘贴 MAX SDK Key", sensitive: true },
      ],
    },
    {
      secretKind: "report_key",
      title: "Report Key",
      description: "用于数据报表回查（可选）。",
      fields: [
        { key: "value", aliases: ["report_key"], label: "Report Key", placeholder: "粘贴 MAX Report Key", sensitive: true },
      ],
    },
    {
      secretKind: "login_password",
      title: "网页登录账号密码",
      description: "仅用于后台门户交互或会话续期（可选）。",
      fields: [
        { key: "username", aliases: ["login_email", "email"], label: "登录邮箱", placeholder: "user@example.com", sensitive: false },
        { key: "password", aliases: ["login_password"], label: "登录密码", placeholder: "输入后台登录密码", sensitive: true },
      ],
    },
  ],
  topon: [
    {
      secretKind: "api_key",
      title: "Publisher Key",
      description: "用于 TopOn 开放 API 查询与创建。",
      fields: [
        { key: "publisher_key", aliases: ["api_key", "value"], label: "Publisher Key", placeholder: "粘贴 TopOn Publisher Key", sensitive: true },
      ],
    },
    {
      secretKind: "login_password",
      title: "网页登录账号密码",
      description: "仅用于后台门户自动化操作。",
      fields: [
        { key: "username", aliases: ["login_email", "email"], label: "登录邮箱", placeholder: "user@example.com", sensitive: false },
        { key: "password", aliases: ["login_password"], label: "登录密码", placeholder: "输入后台登录密码", sensitive: true },
      ],
    },
  ],
  admob: [
    {
      secretKind: "oauth_token",
      title: "OAuth 凭据",
      description: "用于 AdMob 官方 REST API 建应用、管理中介组与 Google Bidding。",
      fields: [
        { key: "client_id", label: "OAuth Client ID（可选）", placeholder: "xxx.apps.googleusercontent.com", sensitive: false },
        { key: "refresh_token", label: "OAuth Refresh Token", placeholder: "粘贴 Refresh Token", sensitive: true },
        { key: "client_secret", label: "OAuth Client Secret / JSON", placeholder: "粘贴 Client Secret 或 OAuth JSON", sensitive: true },
      ],
    },
  ],
  mintegral: [
    {
      secretKind: "api_key",
      title: "API 密钥",
      description: "用于 Mintegral 建应用与创建竞价广告位。",
      fields: [
        { key: "skey", label: "SKey", placeholder: "粘贴 Mintegral SKey", sensitive: true },
        { key: "secret", aliases: ["api_key"], label: "Secret", placeholder: "粘贴 Mintegral Secret", sensitive: true },
      ],
    },
    {
      secretKind: "app_key",
      title: "App Key",
      description: "用于聚合绑定时回填 ad_network_app_key。",
      fields: [
        { key: "value", aliases: ["app_key"], label: "App Key", placeholder: "粘贴 Mintegral App Key", sensitive: true },
      ],
    },
    {
      secretKind: "login_password",
      title: "网页登录账号密码",
      description: "仅用于后台门户交互（可选）。",
      fields: [
        { key: "username", aliases: ["login_email", "email"], label: "登录邮箱", placeholder: "user@example.com", sensitive: false },
        { key: "password", aliases: ["login_password"], label: "登录密码", placeholder: "输入后台登录密码", sensitive: true },
      ],
    },
  ],
  unity: [
    {
      secretKind: "api_key",
      title: "Publisher API 凭据",
      description: "用于 Unity Ads 建应用与创建广告位。",
      fields: [
        { key: "organization_core_id", label: "Organization Core ID", placeholder: "例如 1234567890", sensitive: false },
        { key: "key_id", label: "Key ID", placeholder: "粘贴 Unity API Key ID", sensitive: false },
        { key: "secret_key", label: "Secret Key", placeholder: "粘贴 Unity Secret Key", sensitive: true },
      ],
    },
  ],
  dt_exchange: [
    {
      secretKind: "api_key",
      title: "Management API 凭据",
      description: "用于 DT Exchange (Fyber) 建应用与广告位。",
      fields: [
        { key: "publisher_id", label: "Publisher ID", placeholder: "例如 123456", sensitive: false },
        { key: "client_id", label: "Management Client ID", placeholder: "粘贴 Client ID", sensitive: false },
        { key: "client_secret", label: "Management Client Secret", placeholder: "粘贴 Client Secret", sensitive: true },
      ],
    },
  ],
  liftoff: [
    {
      secretKind: "api_key",
      title: "Publisher API Key",
      description: "用于 Liftoff (Vungle) 建应用与创建插屏/激励/原生位。",
      fields: [
        { key: "secret_token", aliases: ["api_key", "value"], label: "Publisher API Key (secret_token)", placeholder: "粘贴 Liftoff API Key", sensitive: true },
      ],
    },
    {
      secretKind: "login_password",
      title: "网页登录账号密码",
      description: "仅用于后台交互或会话续期。",
      fields: [
        { key: "username", aliases: ["login_email", "email"], label: "登录邮箱", placeholder: "user@example.com", sensitive: false },
        { key: "password", aliases: ["login_password"], label: "登录密码", placeholder: "输入后台登录密码", sensitive: true },
      ],
    },
  ],
  bidmachine: [
    {
      secretKind: "api_key",
      title: "API 凭据",
      description:
        "BidMachine 官方接口 /api/v1/auth 不提供静态 API Key，需使用登录邮箱 + 登录密码通过 Basic Auth 换取 1 小时临时 Token，再搭配 Source ID 调用管理接口。",
      fields: [
        { key: "username", label: "登录邮箱", placeholder: "user@example.com", sensitive: false },
        { key: "password", label: "登录密码", placeholder: "输入 BidMachine 登录密码", sensitive: true },
        { key: "source_id", label: "Source ID", placeholder: "例如 1234", sensitive: false },
      ],
    },
    {
      secretKind: "login_password",
      title: "网页登录账号密码",
      description: "仅用于后台交互或会话续期。",
      fields: [
        { key: "username", aliases: ["login_email", "email"], label: "登录邮箱", placeholder: "user@example.com", sensitive: false },
        { key: "password", aliases: ["login_password"], label: "登录密码", placeholder: "输入后台登录密码", sensitive: true },
      ],
    },
  ],
  bigo: [
    {
      secretKind: "api_key",
      title: "Inventory API 凭据",
      description: "用于 BIGO 过审后通过 API 创建竞价广告位。",
      fields: [
        { key: "developer_id", label: "Developer ID", placeholder: "例如 200000000", sensitive: false },
        { key: "token", aliases: ["api_key"], label: "Inventory API Token", placeholder: "粘贴 API Token", sensitive: true },
      ],
    },
    {
      secretKind: "login_password",
      title: "网页登录账号密码",
      description: "用于无头浏览器 GP 导入创建应用。",
      fields: [
        { key: "username", aliases: ["login_email", "email"], label: "登录邮箱", placeholder: "user@example.com", sensitive: false },
        { key: "password", aliases: ["login_password"], label: "登录密码", placeholder: "输入后台登录密码", sensitive: true },
      ],
    },
  ],
  pangle: [
    {
      secretKind: "api_key",
      title: "Reporting / API 凭据",
      description: "建应用与建位走浏览器路径；此处供校验或报表使用。",
      fields: [
        { key: "user_id", label: "User ID", placeholder: "例如 123456", sensitive: false },
        { key: "role_id", label: "Role ID", placeholder: "例如 123456", sensitive: false },
        { key: "security_key", label: "Security Key", placeholder: "粘贴 Security Key", sensitive: true },
      ],
    },
    {
      secretKind: "login_password",
      title: "网页登录账号密码",
      description: "用于无头浏览器创建应用与 15 个竞价位。",
      fields: [
        { key: "username", aliases: ["login_email", "email"], label: "登录邮箱", placeholder: "user@example.com", sensitive: false },
        { key: "password", aliases: ["login_password"], label: "登录密码", placeholder: "输入后台登录密码", sensitive: true },
      ],
    },
  ],
  kwai: [
    {
      secretKind: "app_key",
      title: "App Key",
      description: "用于 Kwai 广告位与数据对接。",
      fields: [
        { key: "value", aliases: ["app_key", "api_key"], label: "App Key", placeholder: "粘贴 Kwai App Key", sensitive: true },
      ],
    },
    {
      secretKind: "login_password",
      title: "网页登录账号密码",
      description: "仅用于后台交互或会话续期。",
      fields: [
        { key: "username", aliases: ["login_email", "email"], label: "登录邮箱", placeholder: "user@example.com", sensitive: false },
        { key: "password", aliases: ["login_password"], label: "登录密码", placeholder: "输入后台登录密码", sensitive: true },
      ],
    },
  ],
};

export function getSecretGroups(platform: string): SecretGroupDef[] {
  return (
    PLATFORM_SECRET_GROUPS[platform] ?? [
      {
        secretKind: "api_key",
        title: "API Key",
        description: "通用凭据录入。",
        fields: [{ key: "value", aliases: ["api_key"], label: "API Key", placeholder: "粘贴 API Key", sensitive: true }],
      },
    ]
  );
}

export const AD_FORMAT_OPTIONS = [
  { value: "interstitial", label: "插屏" },
  { value: "rewarded", label: "激励视频" },
  { value: "app_open", label: "开屏" },
  { value: "native", label: "原生" },
  { value: "banner", label: "横幅" },
  { value: "mrec", label: "MREC" },
];

export const MIX_FORMAT_OPTIONS = [
  { value: "none", label: "不混出" },
  { value: "splash_mix_interstitial", label: "开屏混插屏" },
  { value: "interstitial_mix_splash", label: "插屏混开屏" },
  { value: "native_mix_banner", label: "原生混横幅" },
];

export const CATEGORY_OPTIONS = [
  { value: "regular_game", label: "常规游戏" },
  { value: "reward_game", label: "网赚游戏" },
  { value: "pdf", label: "PDF" },
  { value: "qr", label: "QR" },
  { value: "wallpaper", label: "壁纸" },
  { value: "download", label: "下载" },
  { value: "utility", label: "通用工具" },
];

export const MEDIATION_OPTIONS = [
  { value: "max", label: "MAX" },
  { value: "topon", label: "TopOn" },
  { value: "admob", label: "AdMob" },
];

export const TOOLS_AD_TYPE_OPTIONS = [
  { value: "plaque", label: "插屏" },
  { value: "splash", label: "开屏" },
  { value: "video", label: "激励" },
  { value: "msg", label: "原生" },
  { value: "banner", label: "横幅" },
];
