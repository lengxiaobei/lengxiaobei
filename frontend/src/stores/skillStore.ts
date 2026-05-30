import { create } from "zustand";
import { apiJson } from "../api/client";
import { useSystemStore } from "./systemStore";

export type Skill = {
  id?: string;
  name: string;
  trigger?: string;
  status: string;
  success_count?: number;
  fail_count?: number;
  total_uses?: number;
  success_rate?: number;
  version?: number;
  source_run_id?: string;
  last_used_at?: number;
  path?: string;
  body?: Record<string, unknown>;
};

type SkillStore = {
  items: Skill[];
  error?: string | null;
  loading: boolean;
  load: () => Promise<void>;
  draft: (name: string, trigger: string, steps: string) => Promise<void>;
  approve: (name: string) => Promise<void>;
  reject: (name: string) => Promise<void>;
  execute: (name: string) => Promise<unknown>;
};

export const useSkillStore = create<SkillStore>((set, get) => ({
  items: [],
  error: null,
  loading: false,
  load: async () => {
    const apiBase = useSystemStore.getState().apiBase;
    set({ loading: true, error: null });
    try {
      const payload = await apiJson<{ items?: Skill[] }>("/api/skills", undefined, apiBase);
      set({ items: payload.items || [] });
    } catch (error) {
      set({ error: error instanceof Error ? error.message : "技能列表加载失败" });
      throw error;
    } finally {
      set({ loading: false });
    }
  },
  draft: async (name, trigger, steps) => {
    const apiBase = useSystemStore.getState().apiBase;
    await apiJson<unknown>("/api/skills/draft", {
      method: "POST",
      body: JSON.stringify({ name, trigger, steps })
    }, apiBase);
    await get().load();
  },
  approve: async (name) => {
    const apiBase = useSystemStore.getState().apiBase;
    await apiJson<unknown>(`/api/skills/${encodeURIComponent(name)}/approve`, { method: "POST" }, apiBase);
    await get().load();
  },
  reject: async (name) => {
    const apiBase = useSystemStore.getState().apiBase;
    await apiJson<unknown>(`/api/skills/${encodeURIComponent(name)}/reject`, { method: "POST" }, apiBase);
    await get().load();
  },
  execute: async (name) => {
    const apiBase = useSystemStore.getState().apiBase;
    const payload = await apiJson<unknown>(`/api/skills/${encodeURIComponent(name)}/execute`, {
      method: "POST",
      body: JSON.stringify({ inputs: {} })
    }, apiBase);
    await get().load();
    return payload;
  }
}));
