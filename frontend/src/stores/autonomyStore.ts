import { create } from "zustand";
import { apiJson } from "../api/client";
import { useSystemStore } from "./systemStore";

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
  error?: string | null;
  loading: boolean;
  load: () => Promise<void>;
  tick: (reason?: string) => Promise<boolean>;
};

export const useAutonomyStore = create<AutonomyState>((set, get) => ({
  goals: [],
  run_count: 0,
  audit: [],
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
  }
}));
