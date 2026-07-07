import { Database, MessageSquare, Pencil, Plus, Search, UploadCloud, Sparkles, Archive, Trash2, Activity, User, Save, RotateCcw, Loader2, ExternalLink } from "lucide-react";
import { FormEvent, ReactNode, useCallback, useEffect, useState } from "react";
import { useMemoryStore } from "../stores/memoryStore";
import { apiJson } from "../api/client";
import { useSystemStore } from "../stores/systemStore";
import { useChatStore } from "../stores/chatStore";

type MemoryCareStats = {
  status: string;
  total_nodes?: number;
  active_nodes?: number;
  archived_nodes?: number;
  by_type?: { type: string; c: number }[];
  last_run_at?: number;
};

type MemoryCareReport = {
  status: string;
  elapsed_ms?: number;
  steps?: Record<string, { status?: string; merged?: number; groups_compressed?: number; archived?: number; deleted?: number; [k: string]: unknown }>;
};

export function MemoryPage() {
  const [query, setQuery] = useState("");
  const [content, setContent] = useState("");
  const service = "manual";
  const { items, tree, treeTotal, treeLoaded, treeHasMore, loading, syncStatus, error, search, loadTree, loadMore, add, importText, updateNode, deleteNode } = useMemoryStore();
  const [memoryCareStats, setMemoryCareStats] = useState<MemoryCareStats | null>(null);
  const [memoryCareReport, setMemoryCareReport] = useState<MemoryCareReport | null>(null);
  const [memoryCareRunning, setMemoryCareRunning] = useState(false);

  useEffect(() => {
    loadTree().catch(() => undefined);
  }, [loadTree]);

  const refreshMemoryCareStats = useCallback(async () => {
    const apiBase = useSystemStore.getState().apiBase;
    try {
      const data = await apiJson<MemoryCareStats>("/api/memory/curator/stats", undefined, apiBase);
      setMemoryCareStats(data);
    } catch {
      // Memory cleanup is optional in lightweight local runs.
    }
  }, []);

  useEffect(() => {
    refreshMemoryCareStats().catch(() => undefined);
  }, [refreshMemoryCareStats]);

  async function runMemoryCare() {
    setMemoryCareRunning(true);
    try {
      const apiBase = useSystemStore.getState().apiBase;
      const report = await apiJson<MemoryCareReport>("/api/memory/curator/run", {
        method: "POST",
        body: JSON.stringify({})
      }, apiBase);
      setMemoryCareReport(report);
      await refreshMemoryCareStats();
      await loadTree();
    } catch (err) {
      setMemoryCareReport({ status: "error" });
    }
    setMemoryCareRunning(false);
  }

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    await search(query).catch(() => undefined);
  }

  async function onAdd(event: FormEvent) {
    event.preventDefault();
    await add(content, "knowledge").then(() => setContent("")).catch(() => undefined);
  }

  async function onImport(event: FormEvent) {
    event.preventDefault();
    await importText(service, content).then(() => setContent("")).catch(() => undefined);
  }

  return (
    <section className="page memory-page">
      <header>
        <h1>记忆</h1>
        <p>冷小北会长期参考的内容：搜索、记录、导入资料都在这里完成。</p>
      </header>
      <PersonalMemoryPanel />
      <ConversationSearchPanel />
      <div className="split">
        <section>
          <h2><Search size={16} /> 搜索记忆</h2>
          {error ? <div className="monitor-error">{friendlyError(error)}</div> : null}
          <form className="search-bar" onSubmit={onSubmit}>
            <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索记录" />
            <button title="搜索"><Search size={18} /></button>
          </form>
          <button className="secondary" onClick={() => loadTree()}><Database size={16} /> 刷新记忆列表 ({treeLoaded}/{treeTotal})</button>
          <div className="list scroll-list">
            {loading && <div className="empty">加载中...</div>}
            {items.map((item) => (
              <MemoryRow
                key={item.id}
                item={item}
                onUpdate={(changes) => updateNode(item.id, changes)}
                onDelete={() => {
                  if (!confirm(`删除这条记录？\n\n${(item.summary || item.content || "").slice(0, 80)}…`)) {
                    return;
                  }
                  void deleteNode(item.id).catch((e) => {
                    alert(`删除失败：${friendlyError(e)}`);
                  });
                }}
              />
            ))}
            {!loading && treeHasMore && (
              <button className="secondary" onClick={() => loadMore()} style={{ width: "100%" }}>
                加载更多 (还有 {treeTotal - treeLoaded} 条)
              </button>
            )}
            {!loading && !treeHasMore && treeTotal > 0 && tree.length > 0 && (
              <div className="empty">已显示全部 {treeTotal} 条记录</div>
            )}
          </div>
        </section>
        <section>
          <h2><Sparkles size={16} /> 记忆整理</h2>
          {memoryCareStats && memoryCareStats.status === "ok" ? (
            <div className="panel" style={{ marginBottom: 12 }}>
              <div className="flex-between" style={{ marginBottom: 8 }}>
                <span><Activity size={14} /> 记忆整理状态</span>
                <button className="btn-sm" onClick={refreshMemoryCareStats}>刷新</button>
              </div>
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8, fontSize: 13 }}>
                <div>常用记录：<strong>{memoryCareStats.active_nodes ?? 0}</strong></div>
                <div>暂存记录：<strong>{memoryCareStats.archived_nodes ?? 0}</strong></div>
                <div>全部记录：<strong>{memoryCareStats.total_nodes ?? 0}</strong></div>
                <div>上次整理：
                  <strong>{memoryCareStats.last_run_at ? new Date(memoryCareStats.last_run_at * 1000).toLocaleString() : "从未"}</strong>
                </div>
              </div>
              {memoryCareStats.by_type && memoryCareStats.by_type.length > 0 && (
                <details style={{ marginTop: 8, fontSize: 12 }}>
                  <summary>记录分类</summary>
                  <div className="list" style={{ marginTop: 4 }}>
                    {memoryCareStats.by_type.map((t) => (
                      <div key={t.type} className="flex-between" style={{ padding: "2px 0" }}>
                        <span>{formatMemoryKind(t.type)}</span><span className="badge">{t.c}</span>
                      </div>
                    ))}
                  </div>
                </details>
              )}
            </div>
          ) : null}
          <button
            onClick={runMemoryCare}
            disabled={memoryCareRunning}
            style={{ width: "100%" }}
            title="合并重复内容，收起较少使用的记录"
          >
            <Sparkles size={14} /> {memoryCareRunning ? "整理中…" : "立即整理记忆"}
          </button>
          {memoryCareReport && memoryCareReport.status !== "unavailable" && (
            <div className="panel" style={{ marginTop: 12 }}>
              <strong><Archive size={14} /> 本次整理结果</strong>
              <div style={{ fontSize: 12, marginTop: 6, display: "grid", gap: 4 }}>
                {formatMemoryCareReport(memoryCareReport).map((line) => (
                  <div key={line}>{line}</div>
                ))}
              </div>
            </div>
          )}
          {memoryCareReport?.status === "unavailable" && (
            <div className="monitor-error" style={{ marginTop: 8 }}>记忆整理服务暂不可用</div>
          )}
        </section>
        <section>
          <h2><Plus size={16} /> 记录 / 导入</h2>
          <form className="stack" onSubmit={onAdd}>
            <textarea value={content} onChange={(event) => setContent(event.target.value)} placeholder="写一条要记住的内容，或粘贴一段资料" />
            <button><Plus size={16} /> 保存为记忆</button>
          </form>
          <form className="stack" onSubmit={onImport}>
            <button><UploadCloud size={16} /> 粘贴资料导入</button>
          </form>
          {syncStatus ? <div className="panel subtle-panel">{formatSyncStatus(syncStatus)}</div> : null}
        </section>
      </div>
    </section>
  );
}

// ── Match-highlight helper ─────────────────────────────────────
// Wrap any occurrence of a query term (case-insensitive) in a <mark>
// span.  Cheap: O(text * terms), terms are typically ≤ 6.  Used to
// answer "why was this result returned" visually.

function highlight(text: string | undefined, terms: string[] | undefined): ReactNode {
  if (!text) return null;
  const truncated = text.length > 240 ? text.slice(0, 240) + "…" : text;
  if (!terms || terms.length === 0) return truncated;
  // Build one combined regex so we walk the text once.  Escape regex meta.
  const escaped = terms
    .map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"))
    .filter(Boolean);
  if (escaped.length === 0) return truncated;
  const re = new RegExp(`(${escaped.join("|")})`, "gi");
  const parts = truncated.split(re);
  return parts.map((p, i) =>
    i % 2 === 1 ? (
      <mark
        key={i}
        style={{ background: "rgba(143, 255, 215, 0.25)", padding: "0 2px", borderRadius: 2 }}
      >
        {p}
      </mark>
    ) : (
      <span key={i}>{p}</span>
    ),
  );
}

function friendlyError(error: unknown): string {
  const raw = error instanceof Error ? error.message : String(error || "");
  if (!raw) return "操作失败，请稍后重试。";
  if (/network|fetch|failed to fetch|timeout/i.test(raw)) {
    return "连接本地服务失败，请确认后端正在运行。";
  }
  if (/401|403|unauthorized|forbidden/i.test(raw)) {
    return "当前没有权限执行这个操作。";
  }
  if (/404|not found/i.test(raw)) {
    return "没有找到对应内容。";
  }
  return raw.length > 96 ? `${raw.slice(0, 95)}…` : raw;
}

function formatMemoryKind(value: string | undefined): string {
  const key = (value || "").toLowerCase();
  const labels: Record<string, string> = {
    conversation: "对话",
    fact: "事实",
    reflection: "复盘",
    knowledge: "知识",
    manual: "手动记录",
    memory: "记忆",
    profile: "个人偏好",
    task: "任务",
    tool: "操作记录",
    document: "文档",
  };
  return labels[key] || "记忆";
}

function formatMatchLabel(score: number): string {
  if (score > 0.6) return "相关度高";
  if (score > 0.3) return "相关度中";
  return "可能相关";
}

function formatSourceLabel(path: string | undefined): string {
  if (!path) return "来源：长期记忆";
  if (path.includes("conversation")) return "来源：历史对话";
  if (path.includes("profile")) return "来源：个人偏好";
  if (path.includes("import") || path.includes("sync")) return "来源：导入资料";
  if (path.includes("manual")) return "来源：手动记录";
  return "来源：长期记忆";
}

function formatSyncStatus(status: unknown): string {
  if (!status || typeof status !== "object") return "导入已提交。";
  const data = status as Record<string, unknown>;
  const ok = data.ok === true || data.status === "ok" || data.status === "completed";
  const count =
    numberValue(data.imported) ??
    numberValue(data.created) ??
    numberValue(data.count) ??
    numberValue(data.nodes);
  if (ok && count != null) return `导入完成，新增或更新 ${count} 条记忆。`;
  if (ok) return "导入完成，记忆库已更新。";
  const message = typeof data.message === "string" ? data.message : typeof data.error === "string" ? data.error : "";
  return message ? `导入未完成：${friendlyError(message)}` : "导入请求已处理。";
}

function formatMemoryCareReport(report: MemoryCareReport): string[] {
  if (report.status === "error") {
    return ["这次整理没有完成，请稍后重试。"];
  }
  const merged = report.steps?.consolidate_duplicates?.merged ?? 0;
  const compressed = report.steps?.compress?.groups_compressed ?? 0;
  const archived = report.steps?.decay?.archived ?? 0;
  const deleted = report.steps?.prune?.deleted ?? 0;
  const lines: string[] = [];
  if (merged > 0) lines.push(`合并了 ${merged} 组重复内容。`);
  if (compressed > 0) lines.push(`整理了 ${compressed} 组旧对话。`);
  if (archived > 0) lines.push(`收起了 ${archived} 条较少使用的记录。`);
  if (deleted > 0) lines.push(`清理了 ${deleted} 条已收起记录。`);
  return lines.length > 0 ? lines : ["没有发现需要整理的内容。"];
}

function numberValue(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function profileTierLabel(tier: ProfileTier): string {
  return tier === "user" ? "个人偏好" : "长期经验";
}

function formatConversationRole(role: string): string {
  if (role === "user") return "你";
  if (role === "assistant") return "冷小北";
  return "对话";
}

function formatChannel(channel: string): string {
  const labels: Record<string, string> = {
    web: "对话",
    desktop: "桌面",
    api: "其他对话",
  };
  return labels[channel] || "历史对话";
}

// ── Personal memory panel ───────────────────────────────────────
// Two editable memory tiers are saved immediately. Backend owns the
// final length cap; the panel only shows the remaining budget.

type ProfileTier = "user" | "memory";

type ProfileSnapshot = {
  user: { text: string; chars: number; limit: number };
  memory: { text: string; chars: number; limit: number };
  injected_preview: string;
};

function PersonalMemoryPanel() {
  const [snap, setSnap] = useState<ProfileSnapshot | null>(null);
  const [drafts, setDrafts] = useState<Record<ProfileTier, string>>({ user: "", memory: "" });
  const [busyTier, setBusyTier] = useState<ProfileTier | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [collapsed, setCollapsed] = useState(true);

  const load = useCallback(async () => {
    setErr(null);
    try {
      const apiBase = useSystemStore.getState().apiBase;
      const data = await apiJson<ProfileSnapshot>("/api/profile", undefined, apiBase);
      setSnap(data);
      setDrafts({ user: data.user.text, memory: data.memory.text });
    } catch (e) {
      setErr(friendlyError(e));
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  async function save(tier: ProfileTier) {
    setBusyTier(tier);
    setErr(null);
    try {
      const apiBase = useSystemStore.getState().apiBase;
      await apiJson(
        `/api/profile/${tier}`,
        { method: "PUT", body: JSON.stringify({ text: drafts[tier] }) },
        apiBase,
      );
      await load();
    } catch (e) {
      setErr(friendlyError(e));
    } finally {
      setBusyTier(null);
    }
  }

  async function clear(tier: ProfileTier) {
    if (!confirm(`清空${profileTierLabel(tier)}？\n后续对话将不再使用这部分记忆。`)) return;
    setBusyTier(tier);
    setErr(null);
    try {
      const apiBase = useSystemStore.getState().apiBase;
      await apiJson(`/api/profile/${tier}`, { method: "DELETE" }, apiBase);
      await load();
    } catch (e) {
      setErr(friendlyError(e));
    } finally {
      setBusyTier(null);
    }
  }

  function dirty(tier: ProfileTier): boolean {
    return snap != null && drafts[tier] !== snap[tier].text;
  }

  return (
    <section style={{ marginBottom: 16 }}>
      <button
        type="button"
        onClick={() => setCollapsed((v) => !v)}
        className="ghost-button"
        style={{ width: "100%", justifyContent: "flex-start", background: "transparent" }}
      >
        <User size={14} />
        <strong style={{ marginLeft: 6 }}>个人偏好与长期经验</strong>
        {snap && (
          <span style={{ marginLeft: 8, fontSize: 12, opacity: 0.7 }}>
            偏好 {snap.user.chars}/{snap.user.limit} · 经验 {snap.memory.chars}/{snap.memory.limit}
          </span>
        )}
        <span style={{ marginLeft: "auto", fontSize: 12, opacity: 0.5 }}>
          {collapsed ? "展开 ▼" : "收起 ▲"}
        </span>
      </button>

      {!collapsed && (
        <div style={{ marginTop: 8, display: "grid", gap: 12 }}>
          {err && (
            <div className="monitor-error" style={{ fontSize: 12 }}>
              {err}
            </div>
          )}
          {!snap && <div className="empty">加载中…</div>}
          {snap && (
            <>
              {(["user", "memory"] as ProfileTier[]).map((tier) => {
                const meta = snap[tier];
                const draftLen = drafts[tier].length;
                const overLimit = draftLen > meta.limit;
                return (
                  <div key={tier} style={{ background: "var(--c-surface)", borderRadius: 6, padding: 10 }}>
                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "baseline",
                        marginBottom: 6,
                      }}
                    >
                      <strong style={{ fontSize: 13 }}>{profileTierLabel(tier)}</strong>
                      <span
                        style={{
                          fontSize: 12,
                          color: overLimit ? "#ff6b6b" : draftLen > meta.limit * 0.85 ? "#f59e0b" : "#8ba8b8",
                        }}
                      >
                        {draftLen} / {meta.limit}
                        {dirty(tier) && <span style={{ marginLeft: 6, color: "#f59e0b" }}>· 未保存</span>}
                      </span>
                    </div>
                    <textarea
                      value={drafts[tier]}
                      onChange={(e) => setDrafts({ ...drafts, [tier]: e.target.value })}
                      placeholder={
                        tier === "user"
                          ? "你的身份、偏好、常用要求。"
                          : "冷小北需要长期记住的事实、经验和教训。"
                      }
                      style={{
                        width: "100%",
                        minHeight: tier === "user" ? 80 : 120,
                        fontFamily: "monospace",
                        fontSize: 12,
                      }}
                    />
                    <div style={{ display: "flex", gap: 6, justifyContent: "flex-end", marginTop: 6 }}>
                      <button
                        type="button"
                        className="btn-sm"
                        onClick={() => clear(tier)}
                        disabled={busyTier === tier || !meta.text}
                        style={{ color: "#ff6b6b" }}
                      >
                        <Trash2 size={12} /> 清空
                      </button>
                      <button
                        type="button"
                        className="btn-sm"
                        onClick={() => setDrafts({ ...drafts, [tier]: meta.text })}
                        disabled={busyTier === tier || !dirty(tier)}
                      >
                        <RotateCcw size={12} /> 撤销改动
                      </button>
                      <button
                        type="button"
                        className="btn-sm"
                        onClick={() => save(tier)}
                        disabled={busyTier === tier || !dirty(tier) || overLimit}
                        style={{ color: "#8fffd7" }}
                      >
                        {busyTier === tier ? <Loader2 className="spin" size={12} /> : <Save size={12} />}
                        {busyTier === tier ? " 保存中…" : " 保存"}
                      </button>
                    </div>
                  </div>
                );
              })}
            </>
          )}
        </div>
      )}
    </section>
  );
}

// ── Memory row with inline edit + delete ───────────────────────
// Click the pencil to swap content for a textarea.  Enter saves,
// Shift+Enter adds a newline, Escape cancels.  Delete is gated by
// confirm() so a stray click doesn't nuke a node.  The store's
// updateNode / deleteNode are optimistic so the edit feels instant.

function MemoryRow({
  item,
  onUpdate,
  onDelete,
}: {
  item: import("../stores/memoryStore").MemoryNode;
  onUpdate: (changes: Record<string, unknown>) => Promise<void>;
  onDelete: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(item.content || "");
  const [saving, setSaving] = useState(false);
  const display = item.summary || item.content;

  // Keep the draft in sync when the underlying node changes (e.g.
  // after a reload) so opening edit mode shows the current value.
  useEffect(() => {
    if (!editing) setDraft(item.content || "");
  }, [item.content, editing]);

  const commit = async () => {
    const trimmed = draft.trim();
    if (!trimmed || trimmed === item.content) {
      setEditing(false);
      setDraft(item.content || "");
      return;
    }
    setSaving(true);
    try {
      await onUpdate({ content: trimmed });
    } catch {
      // store already rolled back; just exit edit mode
    } finally {
      setSaving(false);
      setEditing(false);
    }
  };

  return (
    <article className="row">
      <div className="flex-between">
        <strong>{formatMemoryKind(item.node_type || item.type)}</strong>
        <div style={{ display: "flex", gap: 4, alignItems: "center" }}>
          {typeof item.score === "number" && (
            <span
              className="badge"
              title="和当前搜索的相关程度"
              style={{
                color: item.score > 0.6 ? "#8fffd7" : item.score > 0.3 ? "#f59e0b" : "#8ba8b8",
              }}
            >
              {formatMatchLabel(item.score)}
            </span>
          )}
          {item.archived ? <span className="badge badge-rejected">已收起</span> : null}
          {!editing && (
            <button
              type="button"
              className="btn-sm"
              onClick={() => setEditing(true)}
              title="编辑这条记录"
              style={{ padding: "2px 4px" }}
            >
              <Pencil size={11} />
            </button>
          )}
          <button
            type="button"
            className="btn-sm"
            onClick={onDelete}
            title="删除这条记录(不可恢复)"
            style={{ padding: "2px 4px", color: "#ff6b6b" }}
          >
            <Trash2 size={11} />
          </button>
        </div>
      </div>
      {editing ? (
        <textarea
          autoFocus
          value={draft}
          disabled={saving}
          onChange={(e) => setDraft(e.target.value)}
          onBlur={() => void commit()}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              void commit();
            } else if (e.key === "Escape") {
              e.preventDefault();
              setDraft(item.content || "");
              setEditing(false);
            }
          }}
          style={{
            width: "100%",
            minHeight: 60,
            maxHeight: 240,
            marginTop: 6,
            padding: 6,
            fontFamily: "inherit",
            fontSize: 13,
            lineHeight: 1.5,
            background: "var(--c-bg)",
            color: "var(--c-text)",
            border: "1px solid var(--c-accent)",
            borderRadius: 4,
            resize: "vertical",
          }}
        />
      ) : (
        <p style={{ marginTop: 4 }}>{highlight(display, item.match_terms)}</p>
      )}
      <div className="flex-between" style={{ fontSize: 11, opacity: 0.6 }}>
        <small>{formatSourceLabel(item.path)}</small>
      </div>
    </article>
  );
}

// ── Conversation search ─────────────────────────────────────────
// Debounced search across persisted turns. Clicking a result jumps to
// the matching chat so the user can continue in context.

type ConversationSearchResult = {
  id: string;
  session_id?: string | null;
  role: string;
  channel: string;
  snippet?: string;
  rank?: number;
  created_at: number;
  messages?: Array<{ role?: string; content?: string; ts?: number }>;
};

function ConversationSearchPanel() {
  const [q, setQ] = useState("");
  const [results, setResults] = useState<ConversationSearchResult[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [searched, setSearched] = useState(false);
  const switchSession = useChatStore((s) => s.switchSession);
  const setActiveTab = useSystemStore((s) => s.setActiveTab);

  // 250 ms debounce on typing — FTS5 is fast but the network round-
  // trip is what we're really throttling.
  useEffect(() => {
    const trimmed = q.trim();
    if (!trimmed) {
      setResults([]);
      setSearched(false);
      setError(null);
      return;
    }
    setLoading(true);
    const handle = window.setTimeout(async () => {
      const apiBase = useSystemStore.getState().apiBase;
      try {
        const params = new URLSearchParams();
        params.set("q", trimmed);
        params.set("limit", "20");
        const data = await apiJson<{ results: ConversationSearchResult[]; count: number }>(
          `/api/conversations/search?${params.toString()}`,
          undefined,
          apiBase,
        );
        setResults(data.results || []);
        setError(null);
        setSearched(true);
      } catch (err) {
        setError(friendlyError(err));
        setResults([]);
      } finally {
        setLoading(false);
      }
    }, 250);
    return () => window.clearTimeout(handle);
  }, [q]);

  const jumpToSession = async (sessionId: string | null | undefined) => {
    if (!sessionId) return;
    setActiveTab("chat");
    await switchSession(sessionId);
  };

  const formatWhen = (ts: number) => {
    if (!ts) return "";
    const d = new Date(ts * 1000);
    return d.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
  };

  return (
    <section style={{ marginTop: 16 }}>
      <h2>
        <MessageSquare size={16} /> 会话搜索
        <span style={{ marginLeft: 8, fontSize: 12, opacity: 0.6, fontWeight: "normal" }}>
          搜索你和冷小北的历史对话
        </span>
      </h2>
      <form
        className="search-bar"
        onSubmit={(e) => {
          e.preventDefault();
          // submit is debounced already; Enter just no-ops gracefully
        }}
      >
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="搜「天气」「项目状态」「优化方案」…"
        />
        <button type="submit" title="搜索">
          <Search size={18} />
        </button>
      </form>
      {error && <div className="monitor-error">{error}</div>}
      <div className="list scroll-list" style={{ maxHeight: "40vh" }}>
        {loading && <div className="empty">搜索中…</div>}
        {!loading && searched && results.length === 0 && (
          <div className="empty">没有匹配的历史对话</div>
        )}
        {!loading && !searched && !q.trim() && (
          <div className="empty">输入关键词搜索历史对话</div>
        )}
        {results.map((r) => {
          const preview =
            r.snippet ||
            (r.messages && r.messages[0] && r.messages[0].content) ||
            "";
          return (
            <article className="row" key={r.id}>
              <div className="flex-between">
                <strong style={{ display: "flex", alignItems: "center", gap: 6 }}>
                  {formatConversationRole(r.role)}
                  <span style={{ fontSize: 11, opacity: 0.6 }}>· {formatChannel(r.channel)}</span>
                </strong>
                <span style={{ fontSize: 11, opacity: 0.5 }}>
                  {formatWhen(r.created_at)}
                </span>
              </div>
              <div
                style={{
                  fontSize: 12,
                  margin: "4px 0",
                  opacity: 0.85,
                  whiteSpace: "pre-wrap",
                  wordBreak: "break-word",
                }}
                dangerouslySetInnerHTML={{ __html: highlightSnippet(preview, q) }}
              />
              <div style={{ fontSize: 11, opacity: 0.6, display: "flex", alignItems: "center", gap: 6 }}>
                {r.session_id && (
                  <>
                    <button
                      type="button"
                      className="btn-sm"
                      onClick={() => void jumpToSession(r.session_id)}
                      title="跳到该会话继续对话"
                    >
                      <ExternalLink size={10} /> 跳到会话
                    </button>
                  </>
                )}
              </div>
            </article>
          );
        })}
      </div>
    </section>
  );
}

// Highlight matched terms from backend snippets, with a plain-text
// fallback when a snippet has no explicit markers.
function highlightSnippet(text: string, query: string): string {
  if (!text || !query.trim()) return escapeHtml(text || "");
  // The backend's snippet() output already wraps matches in << >>.
  // Convert them to <mark> so they actually render highlighted.
  let out = escapeHtml(text);
  out = out.replace(/&lt;&lt;/g, "<mark>").replace(/&gt;&gt;/g, "</mark>");
  if (!out.includes("<mark>")) {
    // Plain fallback: highlight the first few case-insensitive matches.
    const terms = query
      .trim()
      .split(/\s+/)
      .filter((t) => t.length >= 1)
      .slice(0, 4);
    for (const term of terms) {
      const safe = escapeHtml(term).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      out = out.replace(new RegExp(safe, "gi"), (m) => `<mark>${m}</mark>`);
    }
  }
  return out;
}

function escapeHtml(s: string): string {
  return s
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}
