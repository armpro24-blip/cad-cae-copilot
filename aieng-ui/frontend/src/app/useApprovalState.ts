import { useCallback, useEffect, useReducer, useState } from "react";

import { api } from "../api";
import type { Notice } from "../appTypes";
import type { ActiveGrant, ApprovalScope, PendingApproval } from "./pendingApprovals";
import type { AgentTranscriptEvent } from "./chatTranscript";
import { applyApprovalEvent } from "./pendingApprovals";

type SetNotice = (notice: Notice | null) => void;

export function useApprovalState({ setNotice, projectId }: { setNotice: SetNotice; projectId: string | null }) {
  const [pendingApprovals, setPendingApprovals] = useState<PendingApproval[]>([]);
  const [grants, setGrants] = useState<ActiveGrant[]>([]);
  const [grantsStale, setGrantsStale] = useState(false);
  const [revision, refreshGrants] = useReducer(n => n + 1, 0);

  useEffect(() => {
    setGrants([]);
    setGrantsStale(false);
  }, [projectId]);

  useEffect(() => {
    if (!projectId) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number;
    async function refresh(id: string) {
      try {
        const result = await api.listAgenticGrants(id, signal);
        if (signal.aborted) return;
        setGrants(result.grants.filter(grant => grant.project_id === id));
        setGrantsStale(false);
      } catch {
        // Keep the last known grants revocable during a temporary outage.
        if (!signal.aborted) setGrantsStale(true);
      }
      if (!signal.aborted) timer = window.setTimeout(() => refresh(id), 10000);
    }
    void refresh(projectId);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [projectId, revision]);

  const revokeGrant = async (id: string) => {
    if (!projectId) return;
    try {
      await api.revokeAgenticGrant(id, projectId);
      setGrants(current => current.filter(grant => grant.id !== id || grant.project_id !== projectId));
      refreshGrants();
    } catch (error) {
      setNotice({ tone: "error", title: "Revoke failed", detail: error instanceof Error ? error.message : String(error) });
    }
  };

  const handleAgentEvent = useCallback((event: AgentTranscriptEvent) => {
    if (event.type === "grant_consumed") {
      if (projectId && event.project_id === projectId) refreshGrants();
      return;
    }
    setPendingApprovals((current) => applyApprovalEvent(current, event));
  }, [projectId]);

  const resolveApproval = useCallback(async (permissionId: string, approved: boolean, scope?: ApprovalScope) => {
    try {
      await api.resolveAgenticPermission(permissionId, approved, undefined, scope);
      if (scope) refreshGrants();
      setPendingApprovals((current) => current.filter((item) => item.permissionId !== permissionId));
    } catch (error) {
      setNotice({
        tone: "error",
        title: "Approval action failed",
        detail: error instanceof Error ? error.message : String(error),
      });
    }
  }, [setNotice]);

  return {
    grants: grants.filter(grant => grant.project_id === projectId && grant.remaining_calls > 0 && grant.expires_at * 1000 > Date.now()),
    grantsStale,
    revokeGrant,
    pendingApprovals,
    handleAgentEvent,
    resolveApproval,
  };
}
