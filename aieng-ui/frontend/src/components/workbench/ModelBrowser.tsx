import { useMemo, useState, type ReactNode } from "react";
import { Anchor, ArrowDownToLine, Box, ChevronRight, Flame, Square } from "lucide-react";

import { hotspotItems, partNodes, setupItems } from "../../app/modelTree";
import type { BrepGraphSnapshot, PickedFace } from "../../appTypes";
import type { CaeSetupOverlayResponse, FieldRegionsDocument, InspectionPlanStatus } from "../../types";

type ModelBrowserProps = {
  brep: BrepGraphSnapshot | null;
  planStatus?: InspectionPlanStatus;
  setup: CaeSetupOverlayResponse | null;
  regions: FieldRegionsDocument | null;
  selection: PickedFace[];
  onSelect(item: PickedFace, additive: boolean): void;
};

const ICONS = { part: Box, load: ArrowDownToLine, support: Anchor, hotspot: Flame, face: Square };

/** What can be selected, by name. Shares its selection with the 3D view. */
export function ModelBrowser({ brep, planStatus, setup, regions, selection, onSelect }: ModelBrowserProps) {
  const parts = useMemo(() => partNodes(brep), [brep]);
  const physics = useMemo(() => setupItems(setup), [setup]);
  const hotspots = useMemo(() => hotspotItems(regions, brep), [regions, brep]);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const selected = new Set(selection.map((item) => item.pointer));

  const row = (item: PickedFace, toggle?: ReactNode) => {
    const Icon = ICONS[item.kind ?? "face"];
    return (
      <div className={`wb-tree-row${item.kind ? "" : " is-child"}`} key={item.pointer}>
        {toggle}
        <button
          type="button"
          className={`wb-tree-item is-${item.kind ?? "face"}`}
          aria-pressed={selected.has(item.pointer)}
          title={item.kind ? item.detail : `${item.detail} · ${item.pointer}`}
          onClick={(event) => onSelect(item, event.shiftKey || event.ctrlKey || event.metaKey)}
        >
          <Icon aria-hidden />
          <span className="wb-ellipsis" data-i18n-skip={item.kind === "part" || item.kind === "hotspot" || undefined}>{item.label}</span>
          <small className="wb-ellipsis">{item.brief}</small>
        </button>
      </div>
    );
  };

  return (
    <nav className="wb-browser" aria-label="Model browser">
      <Section title="Parts" count={parts.length}>
        {parts.map(({ item, faces }) => {
          // A face picked in 3D opens its part, so the tree always shows the selection.
          const open = expanded[item.pointer] ?? faces.some((face) => selected.has(face.pointer));
          return (
            <div key={item.pointer}>
              {row(item, (
                <button
                  type="button"
                  className="wb-tree-toggle"
                  aria-expanded={open}
                  aria-label={`Faces of ${item.label}`}
                  onClick={() => setExpanded((prev) => ({ ...prev, [item.pointer]: !open }))}
                >
                  <ChevronRight aria-hidden />
                </button>
              ))}
              {open && faces.map((face) => row(face))}
            </div>
          );
        })}
        {!parts.length && <p className="wb-empty">No parts listed</p>}
      </Section>
      <Section title="Loads and supports" count={physics.length}>
        {physics.map((item) => row(item))}
        {planStatus === "unverified" ? (
          <div className="wb-note">
            <strong>Imported checks: unverified</strong>
            <p>Import did not apply or run them.</p>
            <p>Ask your agent for a read-only preview of the imported loads and limits.</p>
          </div>
        ) : planStatus === "embedded_unverified" ? (
          <p className="wb-note">Historical checks: unverified. These describe the exported setup, not the current analysis.</p>
        ) : planStatus === "invalid_or_unreadable" ? (
          <p className="wb-note">Cannot read imported checks. Ask the sender for a fresh export.</p>
        ) : !physics.length && <p className="wb-empty">No analysis set up</p>}
      </Section>
      <Section title="Hot spots" count={hotspots.length}>
        {hotspots.map((item) => row(item))}
        {!hotspots.length && <p className="wb-empty">None extracted</p>}
      </Section>
    </nav>
  );
}

function Section({ title, count, children }: { title: string; count: number; children: ReactNode }) {
  return (
    <section>
      <h2><span>{title}</span>{count > 0 && <small>{count}</small>}</h2>
      {children}
    </section>
  );
}
