import { useEffect, useRef, useState } from "react";
import { Download } from "lucide-react";

import { api, type ProjectFile } from "../../api";
import type { Notice } from "../../appTypes";

type ExportMenuProps = {
  projectId: string;
  members?: string[];
  hasResults?: boolean;
  hasProposal?: boolean;
  packetBusy: boolean;
  onEvidencePacket(): void;
  setNotice(notice: Notice | null): void;
};

const FILES: { file: ProjectFile; label: string }[] = [
  { file: "model.step", label: "Model (STEP)" },
  { file: "model.zip", label: "STEP + change list (ZIP)" },
  { file: "drawing.pdf", label: "Drawing (PDF)" },
  { file: "drawing.dxf", label: "Drawing (DXF)" },
  { file: "report.pdf", label: "Report (PDF)" },
  { file: "bom?format=xlsx", label: "Parts list (Excel)" },
];

/** Checked files with notes on what to verify after the import. */
const HANDOFFS: { file: ProjectFile; label: string }[] = [
  { file: "handoff-cad.zip", label: "CAD program" },
  { file: "handoff-abaqus.zip", label: "Abaqus" },
  { file: "handoff-ansys.zip", label: "Ansys" },
  { file: "handoff-nastran.zip", label: "Nastran" },
];

/** Files made from the project as it is now. */
export function ExportMenu({ projectId, members, hasResults, hasProposal, packetBusy, onEvidencePacket, setNotice }: ExportMenuProps) {
  const canExportZip = members?.includes("geometry/source.step") && members.includes("geometry/generated.step");
  const [open, setOpen] = useState(false);
  const [making, setMaking] = useState<ProjectFile | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, [open]);

  async function download(file: ProjectFile) {
    setMaking(file);
    try {
      const url = URL.createObjectURL(await api.projectFile(projectId, file));
      const link = document.createElement("a");
      link.href = url;
      link.download = `${projectId}-${file.startsWith("bom") ? "parts-list.xlsx" : file}`;
      link.click();
      URL.revokeObjectURL(url);
      setOpen(false);
    } catch (err) {
      setNotice({ tone: "error", title: "Export failed", detail: err instanceof Error ? err.message : String(err) });
    } finally {
      setMaking(null);
    }
  }

  return (
    <div className="wb-switcher" ref={rootRef} onKeyDown={(event) => { if (event.key === "Escape") setOpen(false); }}>
      <button type="button" className="wb-button" aria-expanded={open} title="Export files" onClick={() => setOpen(!open)}>
        <Download aria-hidden />
        <span>Export</span>
      </button>
      {open && (
        <div className="wb-popover wb-export-menu">
          {hasProposal && (
            <div className="wb-note">
              Exports use the saved model. To export the proposal, ask your agent to save it first.
            </div>
          )}
          {FILES.filter(({ file }) => file !== "model.zip" || canExportZip).map(({ file, label }) => (
            <button key={file} type="button" className="wb-switcher-item" disabled={making !== null} onClick={() => void download(file)}>
              <span>{making === file ? "Preparing…" : label}</span>
            </button>
          ))}
          <details>
            <summary className="wb-switcher-item">For other software…</summary>
            {HANDOFFS.filter(({ file }) => file === "handoff-cad.zip" || hasResults).map(({ file, label }) => (
              <button key={file} type="button" className="wb-switcher-item" disabled={making !== null} onClick={() => void download(file)}>
                <span>{making === file ? "Preparing…" : label}</span>
              </button>
            ))}
          </details>
          <button
            type="button"
            className="wb-switcher-item"
            disabled={packetBusy}
            title="Evidence packet — the traceability files behind the report"
            onClick={() => { setOpen(false); onEvidencePacket(); }}
          >
            <span>{packetBusy ? "Preparing…" : "Evidence packet"}</span>
          </button>
        </div>
      )}
    </div>
  );
}
