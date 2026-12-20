import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { api } from "../api";
import type { Notice } from "../appTypes";
import type { ProjectRecord, ProjectSummary, RuntimeConfigSnapshot } from "../types";
import { buildFallbackSummary } from "./projectSummary";

export function useProjectState() {
  const [projects, setProjects] = useState<ProjectRecord[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [summary, setSummary] = useState<ProjectSummary | null>(null);
  const [projectName, setProjectName] = useState("STEP workbench project");
  const [busy, setBusy] = useState(false);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);

  const selectedProject = useMemo(
    () => projects.find((item) => item.id === selectedId) ?? null,
    [projects, selectedId],
  );

  const revision = useRef(0);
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
    setProjects(list);
    const candidate = nextSelectedId ?? list.find(item => item.id === preferredId)?.id ?? list[0]?.id ?? null;
    selectionTarget.current = candidate;
    if (candidate !== selectedId) setSummary(null);
    setSelectedId(candidate);
    if (candidate) {
      try {
        const next = await api.getProject(candidate);
        if (request === revision.current) setSummary(next);
      } catch {
        if (request !== revision.current) return;
        const project = list.find((item) => item.id === candidate) ?? null;
        setSummary(project ? buildFallbackSummary(project, runtimeSnapshot) : null);
      }
    } else {
      setSummary(null);
    }
  }, [selectedId]);

  async function refreshFromActivity(projectId?: string | null) {
    // An event for the previous selection must not supersede a user switch.
    if (selectionTarget.current && selectionTarget.current !== projectId) return;
    await refreshProjects(projectId);
  }

  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(null), 5000);
    return () => window.clearTimeout(timer);
  }, [notice]);

  return {
    projects,
    refreshFromActivity,
    selectedId,
    summary,
    setSummary,
    projectName,
    setProjectName,
    busy,
    setBusy,
    selectedFile,
    setSelectedFile,
    notice,
    setNotice,
    selectedProject,
    refreshProjects,
  };
}
