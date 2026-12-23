import { useCallback, useEffect, useState } from "react";

import { api } from "../api";
import { humanizeApiError } from "../app/apiError";
import type { BOMData } from "../types/bom";

type BOMExportFormat = "csv" | "json" | "xlsx";

type BOMPanelProps = {
  projectId?: string | null;
  onNotice?: (title: string, detail: string) => void;
};

export function BOMPanel({ projectId, onNotice }: BOMPanelProps) {
  const [bom, setBom] = useState<BOMData | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [exportFormat, setExportFormat] = useState<BOMExportFormat>("csv");

  const refresh = useCallback(async () => {
    if (!projectId) return;
    setLoading(true);
    setError(null);
    try {
      const data = await api.generateBOM(projectId);
      setBom(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const exportBOM = useCallback(async () => {
    if (!bom || !projectId) return;
    const filename = `bom-${bom.projectId.slice(0, 8)}-${new Date().toISOString().slice(0, 10)}`;
    try {
      const blob = await api.exportBOM(projectId, exportFormat);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${filename}.${exportFormat}`;
      a.click();
      URL.revokeObjectURL(url);
      onNotice?.("Exported", `BOM saved as ${filename}.${exportFormat}`);
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      setError(message);
      onNotice?.("Export failed", message);
    }
  }, [bom, exportFormat, onNotice, projectId]);

  return (
    <section className="bom-panel" aria-label="Bill of materials">
      <h3>Bill of materials</h3>
      {error && <p className="wb-note is-bad" role="alert">{humanizeApiError(error, "Couldn't generate the bill of materials.")}</p>}
      {!projectId && <p className="wb-empty">Select a project to view its BOM.</p>}
      {bom && (bom.items.length ? (
        <div className="lib-table-wrap">
          <table className="lib-table">
            <thead><tr><th>Name</th><th>Qty</th><th>Material</th><th>Type</th></tr></thead>
            <tbody>
              {bom.items.map((item) => (
                <tr key={item.id}>
                  <td data-i18n-skip>{item.name}</td>
                  <td>{item.quantity}</td>
                  <td>{item.material ?? "—"}</td>
                  <td>{item.isStandardPart ? item.standardPartType ?? "Standard" : "Custom"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <p className="wb-empty">No items in BOM.</p>)}
      <div className="lib-actions">
        <select aria-label="Export format" value={exportFormat} onChange={(e) => setExportFormat(e.target.value as BOMExportFormat)}>
          <option value="csv">CSV</option>
          <option value="json">JSON</option>
          <option value="xlsx">XLSX</option>
        </select>
        <button type="button" className="wb-button" onClick={() => void exportBOM()} disabled={!bom}>Export</button>
        <button type="button" className="wb-link" onClick={() => void refresh()} disabled={loading || !projectId}>
          {loading ? "Refreshing…" : "Refresh"}
        </button>
      </div>
    </section>
  );
}
