import { create } from "zustand";
import { apiJson } from "../api/client";
import { useSystemStore } from "./systemStore";

export type MemoryNode = {
  id: string;
  parent_id?: string | null;
  type: string;
  content: string;
  summary?: string;
  path?: string;
  metadata?: Record<string, unknown>;
  updated_at?: number;
};

type MemoryStore = {
  items: MemoryNode[];
  tree: MemoryNode[];
  syncStatus?: unknown;
  error?: string | null;
  loading: boolean;
  search: (query: string) => Promise<void>;
  loadTree: () => Promise<void>;
  add: (content: string, type?: string, parentId?: string) => Promise<void>;
  importText: (service: string, content: string) => Promise<void>;
};

export const useMemoryStore = create<MemoryStore>((set, get) => ({
  items: [],
  tree: [],
  error: null,
  loading: false,
  search: async (query) => {
    const apiBase = useSystemStore.getState().apiBase;
    set({ loading: true, error: null });
    try {
      const payload = await apiJson<{ items?: MemoryNode[] }>(
        `/api/memory/search?q=${encodeURIComponent(query)}&limit=50`,
        undefined,
        apiBase,
      );
      set({ items: payload.items || [] });
    } catch (error) {
      set({ error: error instanceof Error ? error.message : "记忆搜索失败" });
      throw error;
    } finally {
      set({ loading: false });
    }
  },
  loadTree: async () => {
    const apiBase = useSystemStore.getState().apiBase;
    try {
      const payload = await apiJson<{ items?: MemoryNode[] }>("/api/memory/tree?limit=300", undefined, apiBase);
      set({ tree: payload.items || [], items: payload.items || [], error: null });
    } catch (error) {
      set({ error: error instanceof Error ? error.message : "载入记忆树失败" });
      throw error;
    }
  },
  add: async (content, type = "knowledge", parentId) => {
    const apiBase = useSystemStore.getState().apiBase;
    await apiJson<unknown>("/api/memory", {
      method: "POST",
      body: JSON.stringify({ content, type, parent_id: parentId || null })
    }, apiBase);
    await get().loadTree();
  },
  importText: async (service, content) => {
    const apiBase = useSystemStore.getState().apiBase;
    const payload = await apiJson<unknown>("/api/memory/sync/import", {
      method: "POST",
      body: JSON.stringify({ service, content })
    }, apiBase);
    set({ syncStatus: payload });
    await get().loadTree();
  }
}));
