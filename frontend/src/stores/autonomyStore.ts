import { create } from "zustand";
import { apiJson } from "../api/client";
import { useSystemStore } from "./systemStore";

export type ImpactSummary = {
  attempts: number;
  productive_ticks: number;
  tests_added_total: number;
  real_code_changes: number;
  self_ref_changes: number;
  stalled: boolean;
};

export type AutonomyGoal = {
  id: string;
  title: string;
  reference: string;
  objective: string;
  priority: number;
  status: string;
  attempts: number;
  next_actions?: string[];
  evidence?: unknown[];
  impact_summary?: ImpactSummary;
};

export type AutonomyAuditEvent = {
  type: string;
  payload: Record<string, unknown>;
  ts: number;
};

type AutonomyState = {
  goals: AutonomyGoal[];
  run_count: number;
  last_run?: Record<string, unknown>;
  audit: AutonomyAuditEvent[];
  running?: boolean;
  paused?: boolean;
  error?: string | null;
  loading: boolean;
  load: () => Promise<void>;
  tick: (reason?: string) => Promise<boolean>;
  pause: () => Promise<boolean>;
  resume: () => Promise<boolean>;
  completeGoal: (goalId: string, force?: boolean) => Promise<boolean>;
  abandonGoal: (goalId: string, reason?: string) => Promise<boolean>;
  pauseGoal: (goalId: string) => Promise<boolean>;
  resumeGoal: (goalId: string) => Promise<boolean>;
  resetBudget: () => Promise<boolean>;
};

export const useAutonomyStore = create<AutonomyState>((set, get) => ({
  goals: [],
  run_count: 0,
  audit: [],
  paused: false,
  error: null,
  loading: false,
  load: async () => {
    const apiBase = useSystemStore.getState().apiBase;
    try {
      const payload = await apiJson<Partial<AutonomyState>>("/api/autonomy/status", undefined, apiBase);
      set({
        goals: payload.goals || [],
        run_count: payload.run_count || 0,
        last_run: payload.last_run || undefined,
        audit: payload.audit || [],
        running: payload.running,
        paused: !!payload.paused,
        error: null
      });
    } catch (error) {
      set({ error: error instanceof Error ? error.message : "自治状态加载失败" });
      throw error;
    }
  },
  tick: async (reason = "manual from console") => {
    const apiBase = useSystemStore.getState().apiBase;
    set({ loading: true, error: null });
    try {
      const data = await apiJson<{ status?: string }>("/api/autonomy/tick", {
        method: "POST",
        body: JSON.stringify({ reason })
      }, apiBase);
      await get().load();
      return data.status === "completed";
    } catch (error) {
      set({ error: error instanceof Error ? error.message : "自治运行失败" });
      return false;
    } finally {
      set({ loading: false });
    }
  },
  pause: async () => {
    const apiBase = useSystemStore.getState().apiBase;
    try {
      await apiJson("/api/autonomy/pause", { method: "POST" }, apiBase);
      set({ paused: true });
      return true;
    } catch (error) {
      set({ error: error instanceof Error ? error.message : "暂停失败" });
      return false;
    }
  },
  resume: async () => {
    const apiBase = useSystemStore.getState().apiBase;
    try {
      await apiJson("/api/autonomy/resume", { method: "POST" }, apiBase);
      set({ paused: false });
      return true;
    } catch (error) {
      set({ error: error instanceof Error ? error.message : "恢复失败" });
      return false;
    }
  },
  completeGoal: async (goalId, force = false) => {
    const apiBase = useSystemStore.getState().apiBase;
    try {
      await apiJson(`/api/autonomy/goals/${encodeURIComponent(goalId)}/complete`, {
        method: "POST",
        body: JSON.stringify(force ? { force: true, reason: "Forced from console" } : {})
      }, apiBase);
      await get().load();
      return true;
    } catch (error) {
      set({ error: error instanceof Error ? error.message : "完成目标失败" });
      return false;
    }
  },
  abandonGoal: async (goalId, reason = "Abandoned from console") => {
    const apiBase = useSystemStore.getState().apiBase;
    try {
      await apiJson(`/api/autonomy/goals/${encodeURIComponent(goalId)}/abandon`, {
        method: "POST",
        body: JSON.stringify({ reason })
      }, apiBase);
      await get().load();
      return true;
    } catch (error) {
      set({ error: error instanceof Error ? error.message : "放弃目标失败" });
      return false;
    }
  },
  pauseGoal: async (goalId) => {
    const apiBase = useSystemStore.getState().apiBase;
    try {
      await apiJson(`/api/autonomy/goals/${encodeURIComponent(goalId)}/pause`, { method: "POST" }, apiBase);
      await get().load();
      return true;
    } catch (error) {
      set({ error: error instanceof Error ? error.message : "暂停目标失败" });
      return false;
    }
  },
  resumeGoal: async (goalId) => {
    const apiBase = useSystemStore.getState().apiBase;
    try {
      await apiJson(`/api/autonomy/goals/${encodeURIComponent(goalId)}/resume`, { method: "POST" }, apiBase);
      await get().load();
      return true;
    } catch (error) {
      set({ error: error instanceof Error ? error.message : "恢复目标失败" });
      return false;
    }
  },
  resetBudget: async () => {
    const apiBase = useSystemStore.getState().apiBase;
    try {
      await apiJson("/api/autonomy/reset-budget", { method: "POST" }, apiBase);
      await get().load();
      return true;
    } catch (error) {
      set({ error: error instanceof Error ? error.message : "重置预算失败" });
      return false;
    }
  }
}));
