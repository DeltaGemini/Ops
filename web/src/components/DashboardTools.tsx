// SPDX-License-Identifier: AGPL-3.0-or-later
/** The dashboard's buttons in the page header: Edit, Problems only and tile details, or Save, Cancel and Add while
 * the layout is being edited. */
import { SECURITY_WIDGET, UPDATES_WIDGET } from "../layout";
import { DropMenu } from "./DropMenu";
import { ChartIcon, EditIcon, FilterIcon, PlusIcon } from "./Icons";

const WIDGET_NAMES: Record<string, string> = {
  [UPDATES_WIDGET]: "Updates widget",
  [SECURITY_WIDGET]: "Security widget",
};

interface Props {
  editing: boolean;
  saving: boolean;
  onSave: () => void;
  onCancel: () => void;
  onAddGroup: () => void;
  onAddLink: () => void;
  /** Built-in widgets not yet on the dashboard, offered under Add. */
  missingWidgets: string[];
  onAddWidget: (key: string) => void;
  writable: boolean;
  onEdit: () => void;
  hiddenCount: number;
  problemsOnly: boolean;
  onProblemsOnly: (on: boolean) => void;
  /** Phone width: offers the tile details toggle. */
  narrow: boolean;
  details: boolean;
  onDetails: (on: boolean) => void;
}

export function DashboardTools(p: Props) {
  if (p.editing) {
    return (
      <>
        <button className="button primary" onClick={p.onSave} disabled={p.saving}>
          {p.saving ? "Saving…" : "Save"}
        </button>
        <button className="button" onClick={p.onCancel} disabled={p.saving}>
          Cancel
        </button>
        <DropMenu
          title="Add to the dashboard"
          buttonClassName="button"
          label={
            <>
              <PlusIcon /> <span className="header-tool-text">Add</span>
            </>
          }
        >
          {(close) => (
            <>
              <button
                className="menu-item"
                role="menuitem"
                onClick={() => {
                  close();
                  p.onAddGroup();
                }}
              >
                Group
              </button>
              <button
                className="menu-item"
                role="menuitem"
                onClick={() => {
                  close();
                  p.onAddLink();
                }}
              >
                Link…
              </button>
              {p.missingWidgets.map((key) => (
                <button
                  key={key}
                  className="menu-item"
                  role="menuitem"
                  onClick={() => {
                    close();
                    p.onAddWidget(key);
                  }}
                >
                  {WIDGET_NAMES[key] ?? key}
                </button>
              ))}
            </>
          )}
        </DropMenu>
      </>
    );
  }
  return (
    <>
      <button
        className="button"
        onClick={p.onEdit}
        disabled={!p.writable}
        title={p.writable ? "Edit layout" : "Edit the layout on the primary hub"}
        aria-label="Edit layout"
      >
        <EditIcon /> <span className="header-tool-text">Edit</span>
      </button>
      {p.hiddenCount > 0 && <span className="header-tool-note">{p.hiddenCount} hidden</span>}
      <button
        className="icon-button problems-toggle"
        aria-pressed={p.problemsOnly}
        onClick={() => p.onProblemsOnly(!p.problemsOnly)}
        title={p.problemsOnly ? "Show every tile" : "Show only tiles that need attention"}
        aria-label="Problems only"
      >
        <FilterIcon />
      </button>
      {p.narrow && (
        <button
          className="icon-button details-toggle"
          aria-pressed={p.details}
          onClick={() => p.onDetails(!p.details)}
          title={p.details ? "Hide tile details" : "Show tile details"}
          aria-label="Tile details"
        >
          <ChartIcon off={!p.details} />
        </button>
      )}
    </>
  );
}
