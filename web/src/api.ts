// SPDX-License-Identifier: AGPL-3.0-or-later
import type {
  Density,
  PowerAction,
  DeviceToken,
  NewDeviceToken,
  TokenScope,
  ActionInput,
  ActionRun,
  ActionsResponse,
  OpsAction,
  Alert,
  NotificationKind,
  ChartData,
  ControlAction,
  ControlStatus,
  Dashboard,
  AcceptOptions,
  Finding,
  FindingsDay,
  TimelineEvent,
  HostReportStatus,
  TailscaleStatus,
  HubInfo,
  Layout,
  NodePrefs,
  Outage,
  PreviewItem,
  ReleaseNotes,
  ScannerStatus,
  SecuritySummary,
  Theme,
  UpdateJob,
  UpdatePolicy,
  UpdatesResponse,
  WidgetType,
  WidgetView,
  UploadedIcon,
  ImageReport,
  LogTail,
  BackupStatus,
  AutoWindow,
} from "./types";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(`/api/v1${path}`, {
    method,
    credentials: "same-origin",
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    let message = res.statusText;
    try {
      const data = await res.json();
      if (typeof data.detail === "string") message = data.detail;
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, message);
  }
  return (await res.json()) as T;
}

/** The vulnerability report as text, and the file name the hub suggests. */
async function vulnerabilityReport(): Promise<{ text: string; filename: string }> {
  const res = await fetch("/api/v1/security/vulnerabilities.txt", { credentials: "same-origin" });
  if (!res.ok) throw new ApiError(res.status, res.statusText);
  const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") ?? "")?.[1];
  return { text: await res.text(), filename: name ?? "ops-vulnerabilities.txt" };
}

/** Save text as a file from the page itself (a blob, not a download over
 * the network, which some browsers hold back on plain-HTTP sites). */
export function saveText(text: string, filename: string): void {
  saveBlob(new Blob([text], { type: "text/plain;charset=utf-8" }), filename);
}

/** Save a downloaded file from the page itself, as saveText does. */
export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

async function backupFile(name: string): Promise<Blob> {
  const res = await fetch(`/api/v1/backups/${encodeURIComponent(name)}`, { credentials: "same-origin" });
  if (!res.ok) throw new ApiError(res.status, res.statusText);
  return await res.blob();
}

export const api = {
  backups: () => request<BackupStatus>("GET", "/backups"),
  makeBackup: () => request<BackupStatus>("POST", "/backups"),
  backupFile,
  vulnerabilityReport,
  hub: () => request<HubInfo>("GET", "/hub"),
  timeline: (since: number) =>
    request<{ since: number; events: TimelineEvent[] }>("GET", `/timeline?since=${encodeURIComponent(since)}`),
  login: (password: string, remember = true) => request<{ ok: boolean }>("POST", "/auth/login", { password, remember }),
  logout: () => request<{ ok: boolean }>("POST", "/auth/logout"),
  logoutAll: () => request<{ ok: boolean }>("POST", "/auth/logout-all"),
  dashboard: () => request<Dashboard>("GET", "/dashboard"),
  actions: () => request<ActionsResponse>("GET", "/actions"),
  saveAction: (a: ActionInput) => request<OpsAction>("PUT", "/actions", a),
  deleteAction: (id: string) => request<{ ok: boolean }>("DELETE", `/actions/${encodeURIComponent(id)}`),
  tokens: () => request<{ tokens: DeviceToken[]; scopes: TokenScope[] }>("GET", "/tokens"),
  createToken: (name: string, scopes: TokenScope[]) => request<NewDeviceToken>("POST", "/tokens", { name, scopes }),
  deleteToken: (id: string) => request<{ ok: boolean }>("DELETE", `/tokens/${encodeURIComponent(id)}`),
  runAction: (id: string) => request<ActionRun>("POST", `/actions/${encodeURIComponent(id)}/run`),
  powerNode: (node: string, action: PowerAction | "wake") =>
    request<ActionRun>("POST", `/nodes/${encodeURIComponent(node)}/power`, { action, confirm: true }),
  updates: () => request<UpdatesResponse>("GET", "/updates"),
  releaseNotes: (key: string) => request<ReleaseNotes>("GET", `/updates/notes?key=${encodeURIComponent(key)}`),
  previewUpdates: (keys: string[]) => request<{ items: PreviewItem[] }>("POST", "/updates/preview", { keys }),
  snoozeNode: (name: string, hours: number) =>
    request<{ node: string; snoozed_until: number | null }>("PUT", `/nodes/${encodeURIComponent(name)}/snooze`, { hours }),
  applyUpdates: (keys: string[], stopOnFailure = false) =>
    request<UpdateJob>("POST", "/updates/apply", { keys, confirm: true, stop_on_failure: stopOnFailure }),
  rollback: (key: string) => request<UpdateJob>("POST", "/updates/rollback", { key, confirm: true }),
  images: () => request<ImageReport>("GET", "/images"),
  refreshImages: () => request<ImageReport>("POST", "/images/refresh"),
  containerLogs: (node: string, container: string, lines: number) =>
    request<LogTail>(
      "GET",
      `/nodes/${encodeURIComponent(node)}/containers/${encodeURIComponent(container)}/logs?lines=${lines}`,
    ),
  updateJobs: (limit = 20) => request<{ jobs: UpdateJob[] }>("GET", `/updates/jobs?limit=${limit}`),
  controlContainer: (key: string, action: ControlAction) =>
    request<UpdateJob>("POST", "/containers/control", { key, action, confirm: true }),
  setStackMode: (node: string, project: string, together: boolean) =>
    request<{ together: boolean }>("PUT", "/updates/stack", { node, project, together }),
  setAutoWindow: (w: AutoWindow | null) =>
    request<{ auto_window: AutoWindow | null }>("PUT", "/updates/window", w ?? {}),
  setAutoWait: (days: number) => request<{ auto_wait: number }>("PUT", "/updates/wait", { days }),
  setPolicy: (key: string, policy: UpdatePolicy) =>
    request<{ key: string; policy: UpdatePolicy; policy_note: string | null; policy_warning?: string | null }>("PUT", "/updates/policy", {
      key,
      policy,
    }),
  findings: () =>
    request<{
      summary: SecuritySummary;
      items: Finding[];
      scanner: ScannerStatus | null;
      hosts?: HostReportStatus[];
      tailscale?: TailscaleStatus | null;
      trend?: FindingsDay[];
    }>(
      "GET",
      "/security/findings",
    ),
  acceptFinding: (id: string, accepted: boolean, opts: AcceptOptions = {}) =>
    request<{ id: string; accepted: boolean }>("PUT", "/security/accept", {
      id,
      accepted,
      ...(accepted ? { reason: opts.reason || null, days: opts.days ?? null } : {}),
    }),
  acceptFindings: (ids: string[], accepted: boolean, opts: AcceptOptions = {}) =>
    request<{ ids: string[]; accepted: boolean }>("PUT", "/security/accept-many", {
      ids,
      accepted,
      ...(accepted ? { reason: opts.reason || null, days: opts.days ?? null } : {}),
    }),
  uploadBackground: async (file: Blob) => {
    const res = await fetch("/api/v1/background", {
      method: "PUT",
      credentials: "same-origin",
      headers: { "Content-Type": file.type || "application/octet-stream" },
      body: file,
    });
    if (!res.ok) {
      let message = res.statusText;
      try {
        const data = await res.json();
        if (typeof data.detail === "string") message = data.detail;
      } catch {
        /* not JSON */
      }
      throw new ApiError(res.status, message);
    }
    return (await res.json()) as { version: string; opacity: number };
  },
  removeBackground: () => request<{ ok: boolean }>("DELETE", "/background"),
  uploadedIcons: () => request<{ icons: UploadedIcon[]; max_bytes: number }>("GET", "/icons/uploaded"),
  uploadIcon: async (file: File) => {
    const res = await fetch(`/api/v1/icons/uploaded?name=${encodeURIComponent(file.name.slice(0, 120))}`, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": file.type || "application/octet-stream" },
      body: file,
    });
    if (!res.ok) {
      let message = res.statusText;
      try {
        const data = await res.json();
        if (typeof data.detail === "string") message = data.detail;
      } catch {
        /* not JSON */
      }
      throw new ApiError(res.status, message);
    }
    return (await res.json()) as UploadedIcon;
  },
  removeIcon: (ref: string) => request<{ ok: boolean }>("DELETE", `/icons/uploaded/${encodeURIComponent(ref.replace(/^up-/, ""))}`),
  backgroundOpacity: (opacity: number) => request<{ opacity: number }>("PUT", "/background/opacity", { opacity }),
  takeOver: () => request<ControlStatus>("POST", "/control/take-over", { confirm: true }),
  handBack: () => request<ControlStatus>("POST", "/control/hand-back", { confirm: true }),
  updateJob: (id: string) => request<UpdateJob>("GET", `/updates/jobs/${encodeURIComponent(id)}`),
  checkUpdates: () => request<{ started: boolean; running: boolean }>("POST", "/updates/check"),
  saveLayout: (layout: Layout) => request<Layout>("PUT", "/layout", layout),
  themes: () => request<Theme[]>("GET", "/themes"),
  setTheme: (theme: string) => request<{ theme: string }>("PUT", "/theme", { theme }),
  setDensity: (density: Density) => request<{ density: Density }>("PUT", "/density", { density }),
  nodeMetrics: (node: string, window: string) =>
    request<ChartData>("GET", `/nodes/${encodeURIComponent(node)}/metrics?window=${encodeURIComponent(window)}`),
  patchNode: (node: string, body: Partial<Record<keyof NodePrefs | "address", unknown>>) =>
    request<{ ok: boolean; prefs: NodePrefs }>("PATCH", `/nodes/${encodeURIComponent(node)}`, body),
  outages: (days = 30) => request<Outage[]>("GET", `/outages?days=${days}`),
  alerts: () =>
    request<{
      live: Alert[];
      ntfy: { configured: boolean; server: string | null };
      sends_alerts: boolean;
      kinds?: NotificationKind[];
    }>("GET", "/alerts"),
  setAlertKinds: (kinds: Record<string, boolean>) => request<NotificationKind[]>("PUT", "/alerts/kinds", { kinds }),
  testAlert: () => request<{ ok: boolean }>("POST", "/alerts/test"),
  widgetTypes: () => request<WidgetType[]>("GET", "/widgets/types"),
  saveWidget: (body: Record<string, unknown>) =>
    request<{ ok: boolean; configured: boolean; widget: WidgetView | null }>("PUT", "/widgets/config", body),
  deleteWidget: (item: string) => request<{ ok: boolean }>("DELETE", `/widgets/config?item=${encodeURIComponent(item)}`),
};
