import type { ReactNode } from "react";
import {
  Axis3d, Flame, Grid3x3, Maximize, Move3d, ShieldAlert, SquareSplitHorizontal, Weight, type LucideIcon,
} from "lucide-react";

export type ViewName = "iso" | "front" | "right" | "top";

export type ViewerToggle = {
  key: "setup" | "regions" | "markers" | "mesh" | "assembly" | "deform" | "section";
  on: boolean;
  onToggle(): void;
};

const TOGGLES: Record<ViewerToggle["key"], [string, LucideIcon]> = {
  setup: ["Loads and supports", Weight],
  regions: ["All hot spots", Flame],
  markers: ["Peak and minimum", Axis3d],
  mesh: ["Mesh", Grid3x3],
  assembly: ["Assembly problems", ShieldAlert],
  deform: ["Deformed shape", Move3d],
  section: ["Section plane", SquareSplitHorizontal],
};

const VIEWS: Array<[ViewName, string]> = [["iso", "Iso"], ["front", "Front"], ["right", "Right"], ["top", "Top"]];

type ViewerToolbarProps = {
  /** Only what this model can show. */
  toggles: ViewerToggle[];
  onView(view: ViewName): void;
  onFit(): void;
  children?: ReactNode;
};

/** One bar for the camera and every overlay; options of an active tool dock above it. */
export function ViewerToolbar({ toggles, onView, onFit, children }: ViewerToolbarProps) {
  return (
    <div className="viewer-tools">
      {children}
      <div className="viewer-toolbar" role="toolbar" aria-label="View">
        <button type="button" onClick={onFit} title="Fit model (F)" aria-label="Fit model"><Maximize aria-hidden /></button>
        {VIEWS.map(([view, label], index) => (
          <button type="button" key={view} className="is-text" onClick={() => onView(view)} title={`${label} view (${index + 1})`}>
            {label}
          </button>
        ))}
        {toggles.length > 0 && <i className="viewer-toolbar-gap" aria-hidden />}
        {toggles.map(({ key, on, onToggle }) => {
          const [label, Icon] = TOGGLES[key];
          return (
            <button type="button" key={key} aria-pressed={on} aria-label={label} title={label} onClick={onToggle}>
              <Icon aria-hidden />
            </button>
          );
        })}
      </div>
    </div>
  );
}
