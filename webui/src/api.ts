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
  account_identifier?: string;
  account_identifier_kind?: "publisher_id" | "email" | "";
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

export interface DemandTableEntry {
  app_token: string;
  table_id: string;
  view_id: string;
}

export interface SetupStep {
  key: string;
  index: number;
  title: string;
  required: boolean;
  status: "ok" | "todo" | "optional";
  summary: string;
  detail: string;
  target_page: "setup" | "accounts" | "templates";
}

export interface SetupEditableConfig {
  instance_name: string;
  default_regular_game_profile: string;
  tools_api_base_url: string;
  tools_config_base_url: string;
  tools_verify_base_url: string;
  feishu_base_url: string;
  feishu_demand_tables: Record<string, DemandTableEntry>;
  admob_allow_browser: boolean;
  bigo_allow_api_app_create: boolean;
  pangle_l2_mode: "browser" | "api";
}

export interface SetupStatus {
  needs_initial_setup: boolean;
  ready_for_production: boolean;
  config_file_exists: boolean;
  config_path: string;
  env_file_exists: boolean;
  key_backend: string;
  master_key_configured: boolean;
  write_enabled: boolean;
  counts: {
    accounts: number;
    accounts_with_secrets: number;
    profiles: number;
    atoms: number;
    bundles: number;
    apps: number;
  };
  tools_engine: {
    api_base_url: string;
    config_base_url: string;
    verify_base_url: string;
    configured: boolean;
    session_exists: boolean;
  };
  feishu: {
    base_url: string;
    demand_tables: Record<string, DemandTableEntry>;
    table_count: number;
    lark_cli_available: boolean;
  };
  skills: {
    aumo_ops_installed: boolean;
    aumo_monitor_installed: boolean;
    found_paths: string[];
  };
  example_templates: {
    filename: string;
    atoms_count: number;
    bundle_key: string;
  }[];
  editable_config: SetupEditableConfig;
  steps: SetupStep[];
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
  setupStatus: () => request<SetupStatus>("/api/system/setup-status"),
  saveSetupConfig: (body: SetupEditableConfig) =>
    request<{ saved: boolean; config_path: string }>("/api/system/setup-config", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  importExampleTemplates: () =>
    request<{
      imported_atoms_count: number;
      imported_atoms: string[];
      imported_bundles_count: number;
      imported_bundles: string[];
      skipped_files: string[];
    }>("/api/system/import-example-templates", {
      method: "POST",
    }),
  auditLogs: (limit = 50) =>
    request<{ count: number; logs: AuditLogRow[] }>(`/api/system/audit-logs?limit=${limit}`),

  listAccounts: (platform = "") =>
    request<{ count: number; accounts: AccountItem[] }>(
      platform ? `/api/accounts?platform=${encodeURIComponent(platform)}` : "/api/accounts",
    ),
  upsertAccount: (body: {
    account_id?: number;
    platform: string;
    label: string;
    role: string;
    external_account_id: string;
    auth_mode: string;
    status: string;
    metadata?: Record<string, unknown>;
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
  revealSecret: (accountId: number, secretKind: string) =>
    request<{
      account_id: number;
      secret_kind: string;
      exists: boolean;
      payload: Record<string, unknown>;
    }>(`/api/accounts/${accountId}/secret/reveal`, {
      method: "POST",
      body: JSON.stringify({ secret_kind: secretKind }),
    }),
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
    original_atom_key?: string;
    original_version?: number;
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
  deleteBundle: (bundleKey: string, version: number) =>
    request<{ deleted: boolean }>(
      `/api/templates/bundles/${encodeURIComponent(bundleKey)}/${version}`,
      { method: "DELETE" },
    ),
  composeBundle: (bundleKey: string, version?: number) =>
    request<{ resolved: Record<string, unknown> }>(
      version
        ? `/api/templates/bundles/${encodeURIComponent(bundleKey)}/compose?version=${version}`
        : `/api/templates/bundles/${encodeURIComponent(bundleKey)}/compose`,
      { method: "POST" },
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
  updateAppCategory: (pkg: string, category: string) =>
    request<{ app: AppRecord }>(`/api/apps/${encodeURIComponent(pkg)}/category`, {
      method: "PATCH",
      body: JSON.stringify({ category }),
    }),
  checkGpStatus: () =>
    request<{
      checked: number;
      live: number;
      delisted: number;
      needs_review: string[];
      updated_delisted: string[];
      updated_relisted: string[];
    }>("/api/apps/check-gp-status", { method: "POST" }),
};
