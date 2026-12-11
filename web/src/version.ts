// SPDX-License-Identifier: AGPL-3.0-or-later
// The version this dashboard was built as (from package.json, set by Vite).
declare const __OPS_WEB_VERSION__: string;
export const WEB_VERSION = typeof __OPS_WEB_VERSION__ === "string" ? __OPS_WEB_VERSION__ : "";

/** True when the hub was updated after this page loaded (a tab left open). */
export function staleVersion(hubVersion: string | undefined, web = WEB_VERSION): boolean {
  const norm = (v: string) => v.trim().replace(/^v/, "");
  return !!hubVersion && !!web && norm(hubVersion) !== norm(web);
}
