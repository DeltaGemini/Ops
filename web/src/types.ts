// SPDX-License-Identifier: AGPL-3.0-or-later
// Shapes returned by the hub API (/api/v1).

export interface HubInfo {
  name: string;
  role: "primary" | "standby";
  term: number;
  writable: boolean;
  version: string;
}

export interface Port {
  ip: string;
  private: number;
  public?: number | null;
  type: string;
}

export interface Service {
  id: string;
  name: string;
  category: string;
}

export interface Container {
  key: string;
  id: string;
  name: string;
  image: string;
  state: string;
  status: string;
  created: number;
  ports: Port[];
  labels: Record<string, string>;
  service: Service | null;
  url: string | null;
}

export interface HostInfo {
  hostname: string;
  os: string;
  kernel: string;
  arch: string;
  uptime: number;
}

export interface DockerInfo {
  available: boolean;
  version: string;
  error?: string;
}

export interface NodeView {
  name: string;
  key: string;
  online: boolean;
  last_seen: number | null;
  snapshot_at: number | null;
  address: string | null;
  agent_version: string | null;
  host: HostInfo | null;
  docker: DockerInfo | null;
  containers: Container[];
}

export type Size = "s" | "m" | "l";

export interface Group {
  id: string;
  title: string;
  collapsed?: boolean;
  items: string[];
}

export interface ItemOverride {
  title?: string;
  url?: string;
  size?: Size;
}

export interface Layout {
  version: 1;
  groups: Group[];
  hidden: string[];
  overrides: Record<string, ItemOverride>;
}

export interface Dashboard {
  hub: HubInfo;
  generated_at: number;
  nodes: NodeView[];
  layout: Layout;
  theme: string;
}

export interface Theme {
  id: string;
  label: string;
  builtin: boolean;
  base?: "light" | "dark";
  swatches: string[];
  tokens?: Record<string, string>;
}
