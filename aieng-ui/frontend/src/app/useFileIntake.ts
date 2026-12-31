import { useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";

import { api, type Conversion } from "../api";
import type { Notice } from "../appTypes";
import { humanizeApiError } from "./apiError";
import { byAge, comparable } from "./comparison";
import { wayIn } from "./conversion";
import type { useWorkbenchApp } from "./useWorkbenchApp";

type App = Pick<ReturnType<typeof useWorkbenchApp>, "busy" | "setNotice" | "runWorkbenchImportFlow">;

/** A file for the conversion page, with its answer if it was already converted. */
export type Handed = { file: File; result?: Conversion };

/** One way in for every file: what the workbench can show becomes a project, the rest goes to the conversion page. */
export function useFileIntake(app: App, { into, enabled }: { into?: string | null; enabled: boolean }) {
  const [importing, setImporting] = useState(false);
  const [handed, setHanded] = useState<Handed | null>(null);
  const [compared, setCompared] = useState<File[]>([]);
  const [dragging, setDragging] = useState(false);

  function openConversion(next: Handed | null) {
    // The address change renders at once, so the file has to be there before it.
    flushSync(() => setHanded(next));
    window.location.hash = "#convert";
  }

  function openComparison(files: File[]) {
    flushSync(() => setCompared(byAge(files)));
    window.location.hash = "#compare";
  }

  async function run(task: () => Promise<void>) {
    setImporting(true);
    try {
      await task();
    } catch (err) {
      app.setNotice({ tone: "error", title: "Import failed", detail: humanizeApiError(err) });
    } finally {
      setImporting(false);
    }
  }

  async function take(file: File, projectId?: string | null) {
    const way = wayIn(file.name);
    if (way === "convert") return openConversion({ file });
    await run(async () => {
      if (way === "open") return app.runWorkbenchImportFlow(file, projectId);
      app.setNotice({ tone: "info", title: `Importing ${file.name}`, detail: "Converting and checking…", pending: true });
      const result = await api.convertFile(file, "step", {});
      if (result.status === "completed") return importStep(file, result, projectId);
      app.setNotice(null);
      openConversion({ file, result });
    });
  }

  /** Import the STEP file of a finished conversion. What needs a look stays one click away. */
  async function importStep(file: File, result: Conversion, projectId?: string | null) {
    const step = await api.convertedStep(result.download!, result.files!.find((name) => name.endsWith(".step"))!);
    const points = result.warnings?.length ?? 0;
    const after: Partial<Notice> = points
      ? { detail: points === 1 ? "1 point to check" : `${points} points to check`, action: { label: "Show", run: () => openConversion({ file, result }) } }
      : {};
    await app.runWorkbenchImportFlow(step, projectId, after);
  }

  const drop = useRef({ take, into, busy: app.busy || importing });
  drop.current = { take, into, busy: app.busy || importing };

  useEffect(() => {
    // Without these the browser leaves the workbench to open the file itself.
    const over = (event: DragEvent) => {
      if (event.defaultPrevented || !event.dataTransfer?.types.includes("Files")) return;
      event.preventDefault();
      const ready = enabled && !drop.current.busy;
      event.dataTransfer.dropEffect = ready ? "copy" : "none";
      setDragging(ready);
    };
    const leave = (event: DragEvent) => { if (!event.relatedTarget) setDragging(false); };
    const dropped = (event: DragEvent) => {
      setDragging(false);
      if (event.defaultPrevented || !event.dataTransfer?.types.includes("Files")) return;
      event.preventDefault();
      const files = [...event.dataTransfer.files];
      if (!files.length || !enabled || drop.current.busy) return;
      if (files.length === 2 && files.every((file) => comparable(file.name))) openComparison(files);
      else void drop.current.take(files[0], drop.current.into);
    };
    window.addEventListener("dragover", over);
    window.addEventListener("dragleave", leave);
    window.addEventListener("drop", dropped);
    return () => {
      window.removeEventListener("dragover", over);
      window.removeEventListener("dragleave", leave);
      window.removeEventListener("drop", dropped);
    };
  }, [enabled]);

  return { importing, dragging, handed, take, openConverted: (file: File, result: Conversion) => run(() => importStep(file, result)), clearHanded: () => setHanded(null), compared, clearCompared: () => setCompared([]) };
}
