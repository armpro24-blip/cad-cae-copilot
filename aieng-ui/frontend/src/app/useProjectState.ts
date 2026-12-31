import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { api } from "../api";
import type { Notice } from "../appTypes";
import type { AgentActivityEvent } from "../appUtils";
import type { ProjectRecord, ProjectSummary, RuntimeConfigSnapshot } from "../types";
import { isEmbedMode } from "./embed";
import { buildFallbackSummary } from "./projectSummary";
import { useBrowserStorageState } from "./useBrowserStorageState";

export function useProjectState() {
  const [projects, setProjects] = useState<ProjectRecord[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [rememberedId, setRememberedId] = useBrowserStorageState<string | null>(
    "aieng.selectedProjectId", null, { storage: "session", shouldRemove: id => typeof id !== "string" },
  );
  const [summary, setSummary] = useState<ProjectSummary | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<(Notice & { packageUploadId?: string }) | null>(null);

  const selectedProject = useMemo(
    () => projects.find((item) => item.id === selectedId) ?? null,
    [projects, selectedId],
  );

  const revision = useRef(0);
  // A conversion replaces the model even if updated_at and face IDs repeat.
  const [modelEpoch, setModelEpoch] = useState<number | null>(0);
  // Solver evidence can change without updated_at changing. Suspend the old
  // overlay until the latest summary establishes availability and load cases.
  const [solverRevision, setSolverRevision] = useState<number | null>(0);
  const selectionTarget = useRef<string | null>(null);
  const refreshProjects = useCallback(async (
    nextSelectedId?: string | null,
    runtimeSnapshot: RuntimeConfigSnapshot | null = null,
    preferredId = selectedId,
  ) => {
    const request = ++revision.current;
    selectionTarget.current = nextSelectedId ?? preferredId;
    let list: ProjectRecord[];
    try {
      list = await api.listProjects();
    } catch (error) {
      if (request === revision.current) selectionTarget.current = selectedId;
      throw error;
    }
    if (request !== revision.current) return;
    const embed = isEmbedMode();
    const preference = preferredId ?? (embed ? null : rememberedId);
    const candidate = nextSelectedId ?? list.find(item => item.id === preference)?.id ?? list[0]?.id ?? null;
    selectionTarget.current = candidate;
    // Publish a changed asset version with its summary, not the previous
    // package's field choice, when importing into the current project.
    if (candidate !== selectedId) {
      setProjects(list);
      setSummary(null);
    }
    setSelectedId(candidate);
    if (!embed) setRememberedId(candidate);
    if (candidate) {
      try {
        const next = await api.getProject(candidate);
        if (request === revision.current) {
          setSummary(next);
          setSolverRevision(current => current ?? request);
        }
      } catch {
        if (request !== revision.current) return;
        const project = list.find((item) => item.id === candidate) ?? null;
        setSummary(project ? buildFallbackSummary(project, runtimeSnapshot) : null);
      }
    } else {
      setSummary(null);
    }
    if (request === revision.current) {
      setProjects(list);
      setModelEpoch(current => current ?? request);
    }
  }, [selectedId, rememberedId, setRememberedId]);

  async function refreshFromActivity(projectId?: string | null, event?: AgentActivityEvent) {
    // An event for the previous selection must not supersede a user switch.
    if (selectionTarget.current && selectionTarget.current !== projectId) return;
    if (event?.type === "project_changed" && event.tool === "aieng.convert" && event.status === "completed") {
      setModelEpoch(null);
    }
    if (event?.type === "project_changed" && event.tool === "cae.run_solver" && event.status === "completed") {
      setSolverRevision(null);
    }
    await refreshProjects(projectId);
  }

  useEffect(() => {
    if (!notice || notice.pending) return;
    // A failure needs reading, and an action needs reaching.
    const timer = window.setTimeout(() => setNotice(null), notice.action || notice.tone === "error" ? 15000 : 5000);
    return () => window.clearTimeout(timer);
  }, [notice]);

  return {
    projects,
    refreshFromActivity,
    modelEpoch,
    solverRevision,
    selectedId,
    summary,
    setSummary,
    busy,
    setBusy,
    notice,
    setNotice,
    selectedProject,
    refreshProjects,
  };
}
