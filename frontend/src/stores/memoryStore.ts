import { create } from "zustand";
import { apiJson } from "../api/client";
import { useSystemStore } from "./systemStore";

export type MemoryNode = {
  id: string;
  parent_id?: string | null;
  // Backend serialises the field as `node_type`; keep `type` as a legacy alias
  // for older payloads. Always prefer `node_type` when rendering.
  node_type?: string;
  type?: string;
  content: string;
  summary?: string;
  path?: string;
  metadata?: Record<string, unknown>;
  updated_at?: number;
  last_recalled_at?: number;
  recall_count?: number;
  archived?: boolean | number;
};

type MemoryStore = {
  items: MemoryNode[];
  tree: MemoryNode[];
  treeTotal: number;
  treeLoaded: number;
  treeLimit: number;
  treeHasMore: boolean;
  syncStatus?: unknown;
  error?: string | null;
  loading: boolean;
  search: (query: string) => Promise<void>;
  loadTree: (reset?: boolean) => Promise<void>;
  loadMore: () => Promise<void>;
  add: (content: string, type?: string, parentId?: string) => Promise<void>;
  importText: (service: string, content: string) => Promise<void>;
};

export const useMemoryStore = create<MemoryStore>((set, get) => ({
  items: [],
  tree: [],
  treeTotal: 0,
  treeLoaded: 0,
  treeLimit: 500,
  treeHasMore: false,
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
  loadTree: async (reset = true) => {
    const apiBase = useSystemStore.getState().apiBase;
    const state = get();
    const offset = reset ? 0 : state.tree.length;
    const limit = state.treeLimit;
    try {
      const payload = await apiJson<{ items?: MemoryNode[]; total?: number }>(
        `/api/memory/tree?limit=${limit}&offset=${offset}`,
        undefined,
        apiBase,
      );
      const incoming = payload.items || [];
      const merged = reset ? incoming : [...state.tree, ...incoming];
      const total = payload.total ?? merged.length;
      set({
        tree: merged,
        items: merged,
        treeTotal: total,
        treeLoaded: merged.length,
        treeHasMore: merged.length < total,
        error: null,
      });
    } catch (error) {
      set({ error: error instanceof Error ? error.message : "载入记忆树失败" });
      throw error;
    }
  },
  loadMore: async () => {
    await get().loadTree(false);
  },
  add: async (content, type = "knowledge", parentId) => {
    const apiBase = useSystemStore.getState().apiBase;
    await apiJson<unknown>("/api/memory", {
      method: "POST",
      body: JSON.stringify({ content, type, parent_id: parentId || null })
    }, apiBase);
    await get().loadTree(true);
  },
  importText: async (service, content) => {
    const apiBase = useSystemStore.getState().apiBase;
    const payload = await apiJson<unknown>("/api/memory/sync/import", {
      method: "POST",
      body: JSON.stringify({ service, content })
    }, apiBase);
    set({ syncStatus: payload });
    await get().loadTree(true);
  }
}));
