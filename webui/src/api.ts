export interface SecretMeta {
  secret_kind: string;
  key_version: number;
  revision: number;
  updated_at: string;
}

export interface AccountItem {
  id: number;
  platform: string;
  role: string;
  label: string;
  external_account_id: string;
  auth_mode: string;
  status: string;
  revision: number;
  metadata: Record<string, unknown>;
  secrets: SecretMeta[];
  updated_at: string;
}

export interface ProfileBinding {
  account_id: number;
  account_label: string;
  priority: number;
  options: Record<string, unknown>;
}

export interface ProfileItem {
  id: number;
  slug: string;
  display_name: string;
  category: string;
  default_mediation: string;
  description: string;
  is_default: boolean;
  metadata: Record<string, unknown>;
  bindings: Record<string, ProfileBinding>;
}

export interface ToolsSessionStatus {
  api_base_url_configured: boolean;
  config_base_url_configured: boolean;
  verify_base_url_configured: boolean;
  session_file: string;
  session_exists: boolean;
  session_updated_at: string | null;
  note: string;
}

export interface TemplateAtom {
  id: number;
  atom_key: string;
  layer: string;
  version: number;
  name: string;
  platform: string;
  spec: Record<string, unknown>;
  is_active: boolean;
  updated_at: string;
}

export interface TemplateBundle {
  id: number;
  bundle_key: string;
  version: number;
  name: string;
  category: string;
  mediation_platforms: string[];
  atom_refs: Record<string, unknown>;
  is_active: boolean;
  updated_at: string;
}

export interface DiffEntry {
  path: string;
  op: string;
  old: unknown;
  new: unknown;
}

export interface MonitorProfile {
  slug: string;
  app_id: string | null;
  app_name: string | null;
  package_name: string | null;
  internal_code: string | null;
  product_id: string | null;
  mediation: string | null;
  account_label: string | null;
  max_account_label: string | null;
  currency: string | null;
  timezone: string | null;
  main_regions: string[];
  tail_regions: string[];
  focus_regions: string[];
  readiness_status: string | null;
  readiness_note: string | null;
  device_report_enabled: boolean;
  updated_at: string | null;
}

export interface ChangeBatch {
  batch_id: number;
  batch_key: string;
  change_date_utc: string;
  app_name: string;
  package_name: string;
  internal_code: string;
  category: string;
  channel: string;
  title: string;
  reason: string;
  item_count: number;
  status: string;
  verified: boolean;
}

export interface ChangeItem {
  item_id: number;
  scope_level: string;
  placement_name: string;
  network_firm_id: number | null;
  network_name: string;
  ad_source_name: string;
  action_type: string;
  field_name: string;
  old_value: unknown;
  new_value: unknown;
  note: string;
}

export interface MonetyOverview {
  output_mode: string;
  default_adx_scope: string;
  monitor_count: number;
  monitors_dir_exists: boolean;
  by_mediation: Record<string, number>;
  by_readiness: Record<string, number>;
  ledger: {
    db_exists: boolean;
    batch_count: number;
    item_count: number;
    distinct_apps: number;
    latest_change_date_utc: string;
    categories: Record<string, number>;
    channels: Record<string, number>;
  };
  recent_batches: ChangeBatch[];
}

export interface AppRecord {
  id: number;
  package_name: string;
  product_id: string;
  internal_code: string;
  app_name: string;
  category: string;
  store_url: string;
  domain: string;
  is_delisted: boolean;
  asset_count?: number;
  updated_at: string;
}

export interface AppAsset {
  id: number;
  platform: string;
  asset_layer: string;
  asset_role: string;
  external_id: string;
  external_secondary_id: string;
  ad_format: string;
  mix_format: string;
  status: string;
}

export interface SystemHealth {
  status: string;
  version: string;
  db_initialized: boolean;
  table_count: number;
  write_enabled: boolean;
  key_backend: string;
  auth_required: boolean;
  static_ui_ready: boolean;
}

export interface ConfigSummary {
  instance_name: string;
  default_regular_game_profile: string;
  write_policy: Record<string, unknown>;
  platform_policies: Record<string, unknown>;
  monety: Record<string, unknown>;
  tools_engine: Record<string, unknown>;
  feishu_demand_tables: string[];
}

export interface AuditLogRow {
  id: number;
  actor: string;
  action: string;
  target_type: string;
  target_id: string;
  status: string;
  detail: Record<string, unknown>;
  created_at: string;
}

const TOKEN_KEY = "aumo_api_token";

export function getStoredToken(): string {
  try {
    return window.sessionStorage.getItem(TOKEN_KEY) ?? "";
  } catch {
    return "";
  }
}

export function setStoredToken(token: string): void {
  try {
    if (token.trim()) {
      window.sessionStorage.setItem(TOKEN_KEY, token.trim());
    } else {
      window.sessionStorage.removeItem(TOKEN_KEY);
    }
  } catch {
    // Ignore storage access errors in restricted frames.
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers ?? {});
  if (init?.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const token = getStoredToken();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const res = await fetch(path, { ...init, headers });
  if (!res.ok) {
    let message = `HTTP ${res.status}`;
    try {
      const data = (await res.json()) as { detail?: unknown };
      message = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail ?? data);
    } catch {
      // Keep default status message.
    }
    throw new Error(message);
  }
  return (await res.json()) as T;
}

export const api = {
  health: () => request<SystemHealth>("/api/system/health"),
  configSummary: () => request<ConfigSummary>("/api/system/config-summary"),
  auditLogs: (limit = 50) =>
    request<{ count: number; logs: AuditLogRow[] }>(`/api/system/audit-logs?limit=${limit}`),

  listAccounts: (platform = "") =>
    request<{ count: number; accounts: AccountItem[] }>(
      platform ? `/api/accounts?platform=${encodeURIComponent(platform)}` : "/api/accounts",
    ),
  upsertAccount: (body: {
    platform: string;
    label: string;
    role: string;
    external_account_id: string;
    auth_mode: string;
    status: string;
  }) =>
    request<{ account: AccountItem }>("/api/accounts", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  putSecret: (accountId: number, secretKind: string, payload: Record<string, unknown>) =>
    request<{ account_id: number; secret_kind: string; revision: number }>(
      `/api/accounts/${accountId}/secret`,
      {
        method: "PUT",
        body: JSON.stringify({ secret_kind: secretKind, payload }),
      },
    ),
  deleteAccount: (accountId: number) =>
    request<{ deleted: boolean }>(`/api/accounts/${accountId}`, { method: "DELETE" }),
  toolsSession: () => request<ToolsSessionStatus>("/api/accounts/tools-session"),

  listProfiles: (category = "") =>
    request<{ count: number; profiles: ProfileItem[] }>(
      category ? `/api/profiles?category=${encodeURIComponent(category)}` : "/api/profiles",
    ),
  upsertProfile: (body: {
    slug: string;
    display_name: string;
    category: string;
    default_mediation: string;
    description: string;
    is_default: boolean;
    bindings: Record<string, number>;
  }) =>
    request<{ profile: ProfileItem }>("/api/profiles", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  deleteProfile: (slug: string) =>
    request<{ deleted: boolean }>(`/api/profiles/${encodeURIComponent(slug)}`, { method: "DELETE" }),

  listAtoms: (layer = "") =>
    request<{ count: number; atoms: TemplateAtom[] }>(
      layer ? `/api/templates/atoms?layer=${encodeURIComponent(layer)}` : "/api/templates/atoms",
    ),
  saveAtom: (body: {
    atom_key: string;
    layer: string;
    name: string;
    platform: string;
    version: number;
    spec: Record<string, unknown>;
  }) =>
    request<{ atom: TemplateAtom }>("/api/templates/atoms", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  deleteAtom: (atomKey: string, version: number) =>
    request<{ deleted: boolean }>(
      `/api/templates/atoms/${encodeURIComponent(atomKey)}/${version}`,
      { method: "DELETE" },
    ),
  diffSpecs: (before: Record<string, unknown>, after: Record<string, unknown>) =>
    request<{ diff_count: number; diffs: DiffEntry[] }>("/api/templates/diff", {
      method: "POST",
      body: JSON.stringify({ before, after }),
    }),
  listBundles: () => request<{ count: number; bundles: TemplateBundle[] }>("/api/templates/bundles"),
  saveBundle: (body: {
    bundle_key: string;
    name: string;
    category: string;
    version: number;
    mediation_platforms: string[];
    atom_refs: Record<string, unknown>;
  }) =>
    request<{ bundle: TemplateBundle }>("/api/templates/bundles", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  composeBundle: (bundleKey: string, version?: number) =>
    request<{ resolved: Record<string, unknown> }>(
      version
        ? `/api/templates/bundles/${encodeURIComponent(bundleKey)}/compose?version=${version}`
        : `/api/templates/bundles/${encodeURIComponent(bundleKey)}/compose`,
      { method: "POST" },
    ),

  monetyOverview: (outputMode: "internal" | "public_redacted") =>
    request<MonetyOverview>(`/api/monety/overview?output_mode=${outputMode}`),
  monetyMonitors: (outputMode: "internal" | "public_redacted", mediation = "") =>
    request<{ count: number; monitors: MonitorProfile[] }>(
      `/api/monety/monitors?output_mode=${outputMode}${
        mediation ? `&mediation=${encodeURIComponent(mediation)}` : ""
      }`,
    ),
  monetyChanges: (outputMode: "internal" | "public_redacted", app = "", limit = 50) =>
    request<{ count: number; batches: ChangeBatch[] }>(
      `/api/monety/changes?output_mode=${outputMode}&limit=${limit}${
        app ? `&app=${encodeURIComponent(app)}` : ""
      }`,
    ),
  monetyChangeItems: (
    batchId: number,
    outputMode: "internal" | "public_redacted",
    adxScope = "include_all",
  ) =>
    request<{ batch_id: number; count: number; items: ChangeItem[] }>(
      `/api/monety/changes/${batchId}/items?output_mode=${outputMode}&adx_scope=${adxScope}`,
    ),

  listApps: (includeDelisted = true) =>
    request<{ count: number; apps: AppRecord[] }>(
      `/api/apps?include_delisted=${includeDelisted ? "true" : "false"}`,
    ),
  appAssets: (pkg: string) =>
    request<{ app: AppRecord; count: number; assets: AppAsset[] }>(
      `/api/apps/${encodeURIComponent(pkg)}/assets`,
    ),
  toggleDelisted: (pkg: string, isDelisted: boolean) =>
    request<{ app: AppRecord }>(`/api/apps/${encodeURIComponent(pkg)}/delisted`, {
      method: "PATCH",
      body: JSON.stringify({ is_delisted: isDelisted }),
    }),
};
