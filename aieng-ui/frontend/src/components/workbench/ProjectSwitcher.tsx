import { useEffect, useRef, useState } from "react";
import { ChevronDown, Diff, FileOutput, FileUp, Plus, Trash2 } from "lucide-react";

import { api } from "../../api";
import { OPEN_ACCEPT } from "../../app/conversion";
import { formatRelativeTime, projectStatusInfo } from "../../app/projectStatus";
import type { Notice } from "../../appTypes";
import type { ProjectRecord } from "../../types";
import { ConfirmDialog } from "../common";

type ProjectSwitcherProps = {
  projects: ProjectRecord[];
  selectedId: string | null;
  busy: boolean;
  runBusyTask(task: () => Promise<void>): Promise<void>;
  refreshProjects(nextSelectedId?: string | null): Promise<void>;
  onImport(file: File): void;
  setNotice(notice: Notice | null): void;
};

/** Current project, and everything that changes which project is open. */
export function ProjectSwitcher({
  projects, selectedId, busy, runBusyTask, refreshProjects, onImport, setNotice,
}: ProjectSwitcherProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [deleting, setDeleting] = useState<ProjectRecord | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const current = projects.find((project) => project.id === selectedId);
  const shown = projects.filter((project) =>
    `${project.name} ${project.id}`.toLowerCase().includes(query.trim().toLowerCase()));

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, [open]);

  function choose(id: string) {
    setOpen(false);
    setQuery("");
    void refreshProjects(id);
  }

  function create() {
    setOpen(false);
    void runBusyTask(async () => {
      const created = await api.createProject("Untitled project");
      await refreshProjects(created.id);
      setNotice({ tone: "success", title: "Project created", detail: `Created ${created.name}.` });
    });
  }

  function remove(project: ProjectRecord) {
    setDeleting(null);
    void runBusyTask(async () => {
      await api.deleteProject(project.id);
      await refreshProjects(project.id === selectedId ? null : selectedId);
      setNotice({ tone: "success", title: "Project deleted", detail: `Deleted ${project.name}.` });
    });
  }

  return (
    <div className="wb-switcher" ref={rootRef} onKeyDown={(event) => { if (event.key === "Escape") setOpen(false); }}>
      <button type="button" className="wb-switcher-button" aria-expanded={open} onClick={() => setOpen(!open)} title="Switch project">
        {current ? <span data-i18n-skip>{current.name}</span> : <span>No project open</span>}
        <ChevronDown aria-hidden />
      </button>
      {open && (
        <div className="wb-popover wb-switcher-menu">
          <input
            autoFocus
            type="search"
            aria-label="Search projects"
            placeholder="Search projects"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => { if (event.key === "Enter" && shown[0]) choose(shown[0].id); }}
          />
          <div className="wb-switcher-actions">
            <label className="wb-button">
              <FileUp aria-hidden />
              <span>Import as new project</span>
              <input
                type="file"
                accept={OPEN_ACCEPT}
                disabled={busy}
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  if (!file) return;
                  setOpen(false);
                  onImport(file);
                }}
              />
            </label>
            <button type="button" className="wb-button" disabled={busy} onClick={create}>
              <Plus aria-hidden />
              <span>New project</span>
            </button>
            <a className="wb-button" href="#convert" onClick={() => setOpen(false)}>
              <FileOutput aria-hidden />
              <span>Convert a file</span>
            </a>
            <a className="wb-button" href="#compare" onClick={() => setOpen(false)}>
              <Diff aria-hidden />
              <span>Compare two files</span>
            </a>
          </div>
          <ul className="wb-switcher-list">
            {shown.map((project) => {
              const status = projectStatusInfo(project.status, project.last_error);
              return (
                <li key={project.id}>
                  <button
                    type="button"
                    className="wb-switcher-item"
                    aria-current={project.id === selectedId ? "true" : undefined}
                    onClick={() => choose(project.id)}
                  >
                    <span className="wb-ellipsis" data-i18n-skip title={project.name}>{project.name}</span>
                    <small>
                      <i className={`wb-dot is-${status.tone}`} aria-hidden />
                      <span>{status.label}</span>
                      <span>{formatRelativeTime(project.updated_at)}</span>
                    </small>
                  </button>
                  <button
                    type="button"
                    className="wb-icon-button"
                    title="Delete project"
                    aria-label={`Delete project ${project.name}`}
                    onClick={() => setDeleting(project)}
                  >
                    <Trash2 aria-hidden />
                  </button>
                </li>
              );
            })}
            {!shown.length && <li className="wb-empty">No matching project</li>}
          </ul>
        </div>
      )}
      {deleting && (
        <ConfirmDialog
          open
          title={`Delete project "${deleting.name}"?`}
          message="This removes its geometry, package artifacts, and project records and cannot be undone."
          onConfirm={() => remove(deleting)}
          onCancel={() => setDeleting(null)}
        />
      )}
    </div>
  );
}
