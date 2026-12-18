// SPDX-License-Identifier: AGPL-3.0-or-later
// Simple line icons drawn for Ops.
import type { SVGProps } from "react";

function Svg(props: SVGProps<SVGSVGElement>) {
  return (
    <svg
      width="20"
      height="20"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      {...props}
    />
  );
}

export const UpdatesIcon = () => (
  <Svg>
    <path d="M12 3v12" />
    <path d="m7 10 5 5 5-5" />
    <path d="M5 21h14" />
  </Svg>
);

export const ShieldIcon = () => (
  <Svg>
    <path d="M12 3 4.5 6v5.5c0 4.5 3.2 8.2 7.5 9.5 4.3-1.3 7.5-5 7.5-9.5V6L12 3Z" />
    <path d="m9 12 2 2 4-4" />
  </Svg>
);

export const AlertsIcon = () => (
  <Svg>
    <path d="M12 3 2.5 20h19L12 3Z" />
    <path d="M12 10v4" />
    <path d="M12 17.5v.01" />
  </Svg>
);

/** A bell with a line through it: alerts paused. */
export const BellOffIcon = () => (
  <Svg>
    <path d="M6 16V11a6 6 0 0 1 9.5-4.9" />
    <path d="M18 11v5l1.5 2H8" />
    <path d="M10 21h4" />
    <path d="m3 3 18 18" />
  </Svg>
);

export const ThemeIcon = () => (
  <Svg>
    <circle cx="12" cy="12" r="8.5" />
    <path d="M12 3.5v17a8.5 8.5 0 0 0 0-17Z" fill="currentColor" />
  </Svg>
);

export const EditIcon = () => (
  <Svg>
    <path d="M4 20h4L19 9l-4-4L4 16v4Z" />
    <path d="m13.5 6.5 4 4" />
  </Svg>
);

export const GripIcon = () => (
  <Svg>
    <circle cx="9" cy="6" r="1" fill="currentColor" />
    <circle cx="15" cy="6" r="1" fill="currentColor" />
    <circle cx="9" cy="12" r="1" fill="currentColor" />
    <circle cx="15" cy="12" r="1" fill="currentColor" />
    <circle cx="9" cy="18" r="1" fill="currentColor" />
    <circle cx="15" cy="18" r="1" fill="currentColor" />
  </Svg>
);

export const EyeIcon = ({ off = false }: { off?: boolean }) => (
  <Svg>
    <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z" />
    <circle cx="12" cy="12" r="3" />
    {off && <path d="M3 3l18 18" />}
  </Svg>
);

export const ResizeIcon = () => (
  <Svg>
    <path d="M14 4h6v6" />
    <path d="M10 20H4v-6" />
    <path d="M20 4l-7 7" />
    <path d="M4 20l7-7" />
  </Svg>
);

export const LogoutIcon = () => (
  <Svg>
    <path d="M15 4h4v16h-4" />
    <path d="M10 8l-4 4 4 4" />
    <path d="M6 12h10" />
  </Svg>
);

export const TrashIcon = () => (
  <Svg>
    <path d="M4 7h16" />
    <path d="M9 7V4h6v3" />
    <path d="M6 7l1 13h10l1-13" />
  </Svg>
);

export const KeyIcon = () => (
  <Svg>
    <circle cx="8" cy="15" r="4" />
    <path d="m11 12 9-9" />
    <path d="m17 6 3 3" />
    <path d="m15 8 2 2" />
  </Svg>
);

export const PlusIcon = () => (
  <Svg>
    <path d="M12 5v14M5 12h14" />
  </Svg>
);

export const SearchIcon = () => (
  <Svg>
    <circle cx="11" cy="11" r="6.5" />
    <path d="m16 16 4.5 4.5" />
  </Svg>
);

/** A funnel: show only some tiles. */
export const FilterIcon = () => (
  <Svg>
    <path d="M4 5h16l-6.2 7.4V19l-3.6-1.8v-4.8z" />
  </Svg>
);

export const PowerIcon = () => (
  <Svg>
    <path d="M12 3v8" />
    <path d="M6.3 7.2a8 8 0 1 0 11.4 0" />
  </Svg>
);

export const HistoryIcon = () => (
  <Svg>
    <path d="M3 12a9 9 0 1 0 3-6.7" />
    <path d="M3 4v4h4" />
    <path d="M12 7v5l3 2" />
  </Svg>
);

export const PlayIcon = () => (
  <Svg>
    <path d="M7 5v14l11-7z" />
  </Svg>
);

export const StopIcon = () => (
  <Svg>
    <rect x="6" y="6" width="12" height="12" rx="1.5" />
  </Svg>
);

export const RestartIcon = () => (
  <Svg>
    <path d="M20 12a8 8 0 1 1-2.3-5.6" />
    <path d="M20 4v5h-5" />
  </Svg>
);

export const MenuIcon = () => (
  <Svg>
    <circle cx="12" cy="5" r="1.2" />
    <circle cx="12" cy="12" r="1.2" />
    <circle cx="12" cy="19" r="1.2" />
  </Svg>
);

export const ChevronIcon = () => (
  <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="m6 9 6 6 6-6" />
  </svg>
);

/** Bars of a chart; crossed out when details are off. */
export const ChartIcon = ({ off = false }: { off?: boolean }) => (
  <Svg>
    <path d="M4 20h16" />
    <path d="M7 16v-4" />
    <path d="M12 16V7" />
    <path d="M17 16v-6" />
    {off && <path d="m3 3 18 18" />}
  </Svg>
);

export const LogIcon = () => (
  <Svg>
    <path d="M5 3h10l4 4v14H5Z" />
    <path d="M9 11h6" />
    <path d="M9 15h6" />
    <path d="M9 7h3" />
  </Svg>
);
