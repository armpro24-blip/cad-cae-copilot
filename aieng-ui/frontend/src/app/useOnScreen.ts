import { useEffect } from "react";

import { api } from "../api";
import { rememberInAddress } from "./embed";

/** Tell the agent's side which project is on screen: the window last opened, switched or returned to counts. */
export function useOnScreen(projectId: string | null) {
  useEffect(() => {
    if (!projectId) return;
    rememberInAddress(projectId);
    const report = () => {
      if (document.visibilityState === "visible") void api.putViewing(projectId).catch(() => undefined);
    };
    report();
    window.addEventListener("focus", report);
    document.addEventListener("visibilitychange", report);
    return () => {
      window.removeEventListener("focus", report);
      document.removeEventListener("visibilitychange", report);
    };
  }, [projectId]);
}
