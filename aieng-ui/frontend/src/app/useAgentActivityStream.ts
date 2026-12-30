import { useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";

import { api } from "../api";
import type { CadGenerationProgress, ChatHistoryItem, Notice } from "../appTypes";
import type { AgentActivityEvent, LiveSyncStatus } from "../appUtils";
import { applyAgentActivityEvent, createChatId } from "../appUtils";
import type { AutopilotRunState } from "../types";
import type { ChatSession, PersistedChatMessage } from "../api";
import type { AgentTranscriptEvent } from "./chatTranscript";
import {
  isTerminalAutopilotRun,
  nextStatusAfterStreamError,
  shouldKeepAgentBusyForRun,
  shouldPollActivityFallback,
} from "./agentActivityFallback";
import { upsertAutopilotChatItem } from "./chatStateUtils";
import {
  autopilotAgentLabel,
  summarizeAutopilotRun,
} from "./workbenchHelpers";

type UseAgentActivityStreamArgs = {
  selectedId: string | null;
  projectVersion?: string | null;
  geometryVersion: string | null;
  activeSessionId: string | null;
  activeRunId?: string | null;
  agentBusy: boolean;
  cadGenerationProgress: CadGenerationProgress | null;
  refreshProjects(nextSelectedId?: string | null, event?: AgentActivityEvent): Promise<void>;
  refreshViewerAsset(projectId: string, previewUrl?: string | null, previewFormat?: string | null): void;
  stopAutopilotPoll(): void;
  onAutopilotRunUpdate(run: AutopilotRunState): void;
  onChatMessage(message: PersistedChatMessage): void;
  onChatSessionChange(session: ChatSession, action?: string | null): void;
  onChatSessionDelete(sessionId: string): void;
  onAgentEvent(event: AgentTranscriptEvent): void;
  /** The agent asked this window to show a project. */
  onShowProject(projectId: string): void;
  /** The agent built a model in a project this window does not show. */
  onBuiltElsewhere(projectId: string): void;
  setAgentBusy: Dispatch<SetStateAction<boolean>>;
  setNotice: Dispatch<SetStateAction<Notice | null>>;
  setChatHistory: Dispatch<SetStateAction<ChatHistoryItem[]>>;
  setCadGenerationProgress: Dispatch<SetStateAction<CadGenerationProgress | null>>;
  clearStreamingState(): void;
};

export function useAgentActivityStream({
  selectedId,
  projectVersion,
  geometryVersion,
  activeSessionId,
  activeRunId,
  agentBusy,
  cadGenerationProgress,
  refreshProjects,
  refreshViewerAsset,
  stopAutopilotPoll,
  onAutopilotRunUpdate,
  onChatMessage,
  onChatSessionChange,
  onChatSessionDelete,
  onAgentEvent,
  onShowProject,
  onBuiltElsewhere,
  setAgentBusy,
  setNotice,
  setChatHistory,
  setCadGenerationProgress,
  clearStreamingState,
}: UseAgentActivityStreamArgs) {
  const [liveSyncStatus, setLiveSyncStatus] = useState<LiveSyncStatus>("connecting");
  const [liveSyncDetail, setLiveSyncDetail] = useState("Connecting to backend activity stream...");
  const [liveSyncLastEventAt, setLiveSyncLastEventAt] = useState<string | null>(null);
  const selectedIdRef = useRef<string | null>(selectedId);
  const [proposal, setProposal] = useState<{ projectId: string; id: string | null; version?: string } | null>(null);
  const [subscribed, setSubscribed] = useState(false);
  const [selectionVersion, setSelectionVersion] = useState(0);
  const lookup = useRef<AbortController | null>(null);
  const dismissed = useRef<string[]>([]);

  function showProposal(projectId: string, id: string | null, version?: string) {
    if (!id || !dismissed.current.includes(id)) setProposal({ projectId, id, version });
  }
  const activeSessionIdRef = useRef<string | null>(activeSessionId);
  const activeRunIdRef = useRef<string | null | undefined>(activeRunId);
  const onAutopilotRunUpdateRef = useRef(onAutopilotRunUpdate);
  const onChatMessageRef = useRef(onChatMessage);
  const onChatSessionChangeRef = useRef(onChatSessionChange);
  const onChatSessionDeleteRef = useRef(onChatSessionDelete);
  const onAgentEventRef = useRef(onAgentEvent);
  const onShowProjectRef = useRef(onShowProject);
  const onBuiltElsewhereRef = useRef(onBuiltElsewhere);
  // The SSE connection below is created once (deps []) and lives for the hook's
  // whole lifetime, so it must invoke the LATEST props — not the ones captured
  // on mount. Route every externally-supplied callback/setter through a ref that
  // the assignment effect keeps current. This is what the exhaustive-deps
  // suppression on the connection effect used to paper over (a long-lived stream
  // calling stale callbacks: e.g. refreshProjects closing over the first render's
  // runtime snapshot).
  const refreshProjectsRef = useRef(refreshProjects);
  const refreshViewerAssetRef = useRef(refreshViewerAsset);
  const stopAutopilotPollRef = useRef(stopAutopilotPoll);
  const clearStreamingStateRef = useRef(clearStreamingState);
  const setAgentBusyRef = useRef(setAgentBusy);
  const setNoticeRef = useRef(setNotice);
  const setChatHistoryRef = useRef(setChatHistory);
  const setCadGenerationProgressRef = useRef(setCadGenerationProgress);

  useEffect(() => {
    selectedIdRef.current = selectedId;
    setProposal(null);
  }, [selectedId, geometryVersion]);

  // Subscribe first so a completion between selection and connection cannot be lost.
  useEffect(() => {
    if (!selectedId || !projectVersion || !subscribed) return;
    const controller = new AbortController();
    lookup.current = controller;
    void fetch(`${api.base}/api/projects/${encodeURIComponent(selectedId)}/cad-proposal`, { signal: controller.signal })
      .then(response => response.ok ? response.json() : null)
      .then(item => {
        if (!controller.signal.aborted && item?.proposal_id && item.updated_at === projectVersion) {
          showProposal(selectedId, item.proposal_id, projectVersion);
        }
      })
      .catch(error => {
        if (!controller.signal.aborted) console.warn("Proposal lookup failed", error);
      });
    return () => controller.abort();
  }, [selectedId, projectVersion, geometryVersion, subscribed]);

  useEffect(() => {
    activeSessionIdRef.current = activeSessionId;
  }, [activeSessionId]);

  useEffect(() => {
    activeRunIdRef.current = activeRunId;
  }, [activeRunId]);

  useEffect(() => {
    onAutopilotRunUpdateRef.current = onAutopilotRunUpdate;
    onChatMessageRef.current = onChatMessage;
    onChatSessionChangeRef.current = onChatSessionChange;
    onChatSessionDeleteRef.current = onChatSessionDelete;
    onAgentEventRef.current = onAgentEvent;
    onShowProjectRef.current = onShowProject;
    onBuiltElsewhereRef.current = onBuiltElsewhere;
    refreshProjectsRef.current = refreshProjects;
    refreshViewerAssetRef.current = refreshViewerAsset;
    stopAutopilotPollRef.current = stopAutopilotPoll;
    clearStreamingStateRef.current = clearStreamingState;
    setAgentBusyRef.current = setAgentBusy;
    setNoticeRef.current = setNotice;
    setChatHistoryRef.current = setChatHistory;
    setCadGenerationProgressRef.current = setCadGenerationProgress;
  }, [
    onAutopilotRunUpdate,
    onChatMessage,
    onChatSessionChange,
    onChatSessionDelete,
    onAgentEvent,
    refreshProjects,
    refreshViewerAsset,
    stopAutopilotPoll,
    clearStreamingState,
    setAgentBusy,
    setNotice,
    setChatHistory,
    setCadGenerationProgress,
  ]);

  useEffect(() => {
    const url = `${api.base}/api/agent-activity/stream`;
    const source = new EventSource(url);
    let disconnected = false;
    source.onopen = () => {
      // The stream doesn't replay events missed before the first fallback poll.
      if (disconnected && selectedIdRef.current) void refreshProjectsRef.current(selectedIdRef.current);
      disconnected = false;
      setLiveSyncStatus("live");
      setLiveSyncDetail("Live updates connected");
    };
    source.onmessage = (msg) => {
      let event: AgentActivityEvent;
      try {
        event = JSON.parse(msg.data) as AgentActivityEvent;
      } catch {
        return;
      }
      setLiveSyncLastEventAt(new Date().toISOString());
      if (event.type === "connected") {
        setSelectionVersion(value => value + 1);
        setSubscribed(true);
        setLiveSyncStatus("live");
        setLiveSyncDetail("Live updates connected");
        return;
      }

      const current = selectedIdRef.current;
      if (event.type === "selection_changed") {
        if (event.project_id === current) setSelectionVersion(value => value + 1);
        return;
      }
      if (event.type === "show_project") {
        if (event.project_id && event.project_id !== current) onShowProjectRef.current(event.project_id);
        return;
      }
      const currentSession = activeSessionIdRef.current;
      const isBuildDone =
        event.type === "tool_completed" &&
        event.tool === "cad.execute_build123d" &&
        event.status === "ok" &&
        Boolean(event.project_id);
      const isProjectChange = event.type === "project_changed" && Boolean(event.project_id);
      const isViewerAssetChange = event.type === "viewer_asset_changed" && Boolean(event.project_id);
      const isForCurrent = !event.project_id || !current || event.project_id === current;

      const validationPreview = event.tool === "cad.validate_subpart" && event.write_files === false;
      if (current && event.project_id === current && (isProjectChange || isViewerAssetChange ||
          ((event.tool === "cad.execute_build123d" || validationPreview) && event.type === "tool_started"))) {
        lookup.current?.abort();
        setProposal(null);
      }
      if ((isBuildDone && event.write_files === false) ||
          (validationPreview && event.type === "tool_completed" && event.status === "ok")) {
        if (isBuildDone && event.project_id === current) setCadGenerationProgressRef.current(null);
        if (current && event.project_id === current && event.proposal_id !== undefined) {
          lookup.current?.abort();
          showProposal(current, event.proposal_id, event.updated_at);
        }
        return;
      }

      if (isForCurrent) {
        setCadGenerationProgressRef.current((prev) => applyAgentActivityEvent(prev, event));
      }

      if ((isBuildDone || isViewerAssetChange) && !isForCurrent && event.project_id) {
        void refreshProjectsRef.current(selectedIdRef.current);
        onBuiltElsewhereRef.current(event.project_id);
        return;
      }

      if (isBuildDone && event.project_id) {
        refreshViewerAssetRef.current(event.project_id, event.preview_url, event.preview_format);
        void refreshProjectsRef.current(event.project_id);
        window.setTimeout(() => setCadGenerationProgressRef.current(null), 1500);
      }

      if (event.type === "autopilot_update") {
        const run = event.run as AutopilotRunState | undefined;
        if (!run?.run_id) return;
        onAutopilotRunUpdateRef.current(run);
        const matchesCurrentProject = !run.project_id || !current || run.project_id === current;
        const matchesCurrentSession = !run.session_id || !currentSession || run.session_id === currentSession;
        if (!matchesCurrentProject || !matchesCurrentSession) return;
        setAgentBusyRef.current(shouldKeepAgentBusyForRun(run));
        if (isTerminalAutopilotRun(run)) {
          stopAutopilotPollRef.current();
          clearStreamingStateRef.current();
        }
        setChatHistoryRef.current((currentHistory) => upsertAutopilotChatItem(currentHistory, run));
        if (run.status === "chatting") {
          stopAutopilotPollRef.current();
          clearStreamingStateRef.current();
          return;
        }
        if (isTerminalAutopilotRun(run)) {
          setNoticeRef.current({
            tone: run.status === "completed" ? "success" : run.status === "awaiting_approval" ? "info" : "error",
            title: `${autopilotAgentLabel(run)} — ${run.status}`,
            detail: summarizeAutopilotRun(run),
          });
        }
        return;
      }

      if (event.type === "chat_message") {
        const message = event.chat_message as PersistedChatMessage | undefined;
        if (!message?.id) return;
        if (message.project_id && current && message.project_id !== current) return;
        if (message.session_id && currentSession && message.session_id !== currentSession) return;
        onChatMessageRef.current(message);
        return;
      }

      if (event.type === "chat_session_changed") {
        const session = event.session as ChatSession | undefined;
        if (!session?.id) return;
        if (session.project_id && current && session.project_id !== current) return;
        onChatSessionChangeRef.current(session, event.action);
        return;
      }

      if (event.type === "chat_session_deleted") {
        if (event.project_id && current && event.project_id !== current) return;
        if (event.session_id) onChatSessionDeleteRef.current(event.session_id);
        return;
      }

      if (
        event.type === "agent_message" ||
        event.type === "tool_started" ||
        event.type === "tool_completed" ||
        event.type === "tool_failed" ||
        event.type === "approval_requested" ||
        event.type === "approval_resolved" ||
        event.type === "grant_consumed" ||
        event.type === "ask_user_requested" ||
        event.type === "agent_plan_created" ||
        event.type === "agent_plan_step_updated" ||
        event.type === "agent_phase_changed" ||
        event.type === "artifact_ready" ||
        event.type === "run_status_changed" ||
        event.type === "run_cancelled"
      ) {
        if (event.project_id && current && event.project_id !== current) return;
        if (event.session_id && currentSession && event.session_id !== currentSession) return;
        onAgentEventRef.current(event as AgentTranscriptEvent);
        return;
      }

      if (!isForCurrent) return;
      if (isProjectChange && event.tool === "cae.run_solver" && !current) return;

      if (isViewerAssetChange && event.project_id) {
        refreshViewerAssetRef.current(event.project_id, event.preview_url, event.preview_format);
      }

      if ((isProjectChange || isViewerAssetChange) && event.project_id) {
        void refreshProjectsRef.current(event.project_id, event);
      }

    };
    source.onerror = () => {
      setSubscribed(false);
      setProposal(null);
      disconnected = true;
      setLiveSyncStatus((current) => nextStatusAfterStreamError(current));
      setLiveSyncDetail("Live stream disconnected; browser will auto-reconnect and polling fallback is active.");
    };
    return () => source.close();
  }, []);

  useEffect(() => {
    if (!selectedId) return;
    const shouldPoll = shouldPollActivityFallback({ selectedId, liveSyncStatus, agentBusy, cadGenerationProgress });
    if (!shouldPoll) return;
    // "offline" stays until a request succeeds, so the message does not flicker.
    setLiveSyncStatus((status) => (status === "offline" ? status : "polling"));
    setLiveSyncDetail("Live stream unavailable; polling project state every 2.5s.");
    const timer = window.setInterval(() => {
      const current = selectedIdRef.current;
      if (current) {
        setSelectionVersion(value => value + 1);
        void refreshProjectsRef.current(current).then(
          () => setLiveSyncStatus((status) => (status === "offline" ? "polling" : status)),
          () => setLiveSyncStatus((status) => (status === "live" ? status : "offline")),
        );
      }
      const runId = activeRunIdRef.current;
      if (runId) {
        void api.getAutopilotRun(runId)
          .then((run) => {
            onAutopilotRunUpdateRef.current(run);
            setChatHistoryRef.current((currentHistory) => upsertAutopilotChatItem(currentHistory, run));
            setAgentBusyRef.current(shouldKeepAgentBusyForRun(run));
            if (isTerminalAutopilotRun(run)) {
              stopAutopilotPollRef.current();
              clearStreamingStateRef.current();
            }
          })
          .catch(() => {});
      }
    }, 2500);
    return () => window.clearInterval(timer);
  }, [agentBusy, cadGenerationProgress, liveSyncStatus, selectedId]);

  return {
    proposal: proposal?.projectId === selectedId && (!proposal.version || proposal.version === projectVersion)
      ? { projectId: proposal.projectId, url: proposal.id
          ? `${api.base}/api/projects/${encodeURIComponent(proposal.projectId)}/cad-proposal/${encodeURIComponent(proposal.id)}`
          : null }
      : null,
    dismissProposal: () => {
      lookup.current?.abort();
      // Retain at most as many dismissed IDs as the server can still offer.
      if (proposal?.id) dismissed.current = [...dismissed.current.slice(-7), proposal.id];
      setProposal(null);
    },
    liveSyncStatus,
    liveSyncDetail,
    liveSyncLastEventAt,
    selectionVersion,
  };
}
