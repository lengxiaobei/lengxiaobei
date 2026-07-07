import { create } from "zustand";
import { apiJson, ApiError } from "../api/client";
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
  // Explainability fields populated by /api/memory/search.
  score?: number;
  vector_backend?: string;
  match_terms?: string[];
};

export function formatMemoryStoreError(error: unknown, fallback: string): string {
  const raw = String(error || "");
  if (error instanceof ApiError && error.status === 404) {
    return "没有找到对应内容。";
  }
  if (error instanceof ApiError && error.status >= 500) {
    return "本地记忆服务没有稳定返回，请稍后重试。";
  }
  if (/network|fetch|failed to fetch|timeout/i.test(raw)) {
    return "连接本地记忆服务失败，请确认后端正在运行。";
  }
  if (/401|403|unauthorized|forbidden/i.test(raw)) {
    return "当前没有权限执行这个操作。";
  }
  if (/404|not found/i.test(raw)) {
    return "没有找到对应内容。";
  }
  return fallback;
}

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
  updateNode: (id: string, changes: Record<string, unknown>) => Promise<void>;
  deleteNode: (id: string) => Promise<void>;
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
      set({ error: formatMemoryStoreError(error, "记忆搜索失败，请稍后重试。") });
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
      set({ error: formatMemoryStoreError(error, "载入记忆列表失败，请稍后重试。") });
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
    const payload = await apiJson<unknown>("/api/memory/import", {
      method: "POST",
      body: JSON.stringify({ service, content })
    }, apiBase);
    set({ syncStatus: payload });
    await get().loadTree(true);
  },
  updateNode: async (id, changes) => {
    const apiBase = useSystemStore.getState().apiBase;
    // Optimistic update on the local list so the edit feels instant.
    // Roll back + reload on failure (the server is authoritative).
    const before = get().tree;
    const apply = (n: MemoryNode): MemoryNode => ({ ...n, ...changes });
    set({
      tree: before.map((n) => (n.id === id ? apply(n) : n)),
      items: get().items.map((n) => (n.id === id ? apply(n) : n)),
    });
    try {
      await apiJson<unknown>(`/api/memory/${encodeURIComponent(id)}`, {
        method: "PATCH",
        body: JSON.stringify(changes),
      }, apiBase);
    } catch (err) {
      set({ tree: before, items: before });
      throw err;
    }
  },
  deleteNode: async (id) => {
    const apiBase = useSystemStore.getState().apiBase;
    const before = get().tree;
    const beforeItems = get().items;
    // Optimistic remove — both lists may contain the node.
    set({
      tree: before.filter((n) => n.id !== id),
      items: beforeItems.filter((n) => n.id !== id),
    });
    try {
      await apiJson<unknown>(`/api/memory/${encodeURIComponent(id)}`, {
        method: "DELETE",
      }, apiBase);
    } catch (err) {
      set({ tree: before, items: beforeItems });
      throw err;
    }
  }
}));
