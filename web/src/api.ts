// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Dashboard, HubInfo, Layout, Theme } from "./types";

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

export const api = {
  hub: () => request<HubInfo>("GET", "/hub"),
  login: (password: string) => request<{ ok: boolean }>("POST", "/auth/login", { password }),
  logout: () => request<{ ok: boolean }>("POST", "/auth/logout"),
  dashboard: () => request<Dashboard>("GET", "/dashboard"),
  saveLayout: (layout: Layout) => request<Layout>("PUT", "/layout", layout),
  themes: () => request<Theme[]>("GET", "/themes"),
  setTheme: (theme: string) => request<{ theme: string }>("PUT", "/theme", { theme }),
};
