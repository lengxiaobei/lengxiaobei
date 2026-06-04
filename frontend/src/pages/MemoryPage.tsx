import { Database, Plus, Search, UploadCloud, Sparkles, Archive, Trash2, Activity } from "lucide-react";
import { FormEvent, useCallback, useEffect, useState } from "react";
import { useMemoryStore } from "../stores/memoryStore";
import { apiJson } from "../api/client";
import { useSystemStore } from "../stores/systemStore";

type CuratorStats = {
  status: string;
  total_nodes?: number;
  active_nodes?: number;
  archived_nodes?: number;
  by_type?: { type: string; c: number }[];
  last_run_at?: number;
};

type CuratorReport = {
  status: string;
  elapsed_ms?: number;
  steps?: Record<string, { status?: string; merged?: number; groups_compressed?: number; archived?: number; deleted?: number; [k: string]: unknown }>;
};

export function MemoryPage() {
  const [query, setQuery] = useState("");
  const [content, setContent] = useState("");
  const [service, setService] = useState("manual");
  const { items, tree, treeTotal, treeLoaded, treeHasMore, loading, syncStatus, error, search, loadTree, loadMore, add, importText } = useMemoryStore();
  const [curatorStats, setCuratorStats] = useState<CuratorStats | null>(null);
  const [curatorReport, setCuratorReport] = useState<CuratorReport | null>(null);
  const [curatorRunning, setCuratorRunning] = useState(false);

  useEffect(() => {
    loadTree().catch(() => undefined);
  }, [loadTree]);

  const refreshCuratorStats = useCallback(async () => {
    const apiBase = useSystemStore.getState().apiBase;
    try {
      const data = await apiJson<CuratorStats>("/api/memory/curator/stats", undefined, apiBase);
      setCuratorStats(data);
    } catch {
      // curator may not be available in some runtimes
    }
  }, []);

  useEffect(() => {
    refreshCuratorStats().catch(() => undefined);
  }, [refreshCuratorStats]);

  async function runCurator() {
    setCuratorRunning(true);
    try {
      const apiBase = useSystemStore.getState().apiBase;
      const report = await apiJson<CuratorReport>("/api/memory/curator/run", {
        method: "POST",
        body: JSON.stringify({})
      }, apiBase);
      setCuratorReport(report);
      await refreshCuratorStats();
      await loadTree();
    } catch (err) {
      setCuratorReport({ status: "error", steps: { error: { status: String(err) } } });
    }
    setCuratorRunning(false);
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
        <h1>记忆树</h1>
        <p>冷小北自己的长期记忆：搜索、写入、导入资料都在这里完成。</p>
      </header>
      <div className="split">
        <section>
          <h2><Search size={16} /> 搜索 / 树</h2>
          {error ? <div className="monitor-error">{error}</div> : null}
          <form className="search-bar" onSubmit={onSubmit}>
            <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="搜索记忆节点" />
            <button title="搜索"><Search size={18} /></button>
          </form>
          <button className="secondary" onClick={() => loadTree()}><Database size={16} /> 载入记忆树 ({treeLoaded}/{treeTotal})</button>
          <div className="list scroll-list">
            {loading && <div className="empty">加载中...</div>}
            {items.map((item) => (
              <article className="row" key={item.id}>
                <div className="flex-between">
                  <strong>{item.node_type || item.type || "memory"}</strong>
                  {item.archived ? <span className="badge badge-rejected">已归档</span> : null}
                </div>
                <p>{item.summary || item.content}</p>
                <small>{item.path}</small>
              </article>
            ))}
            {!loading && treeHasMore && (
              <button className="secondary" onClick={() => loadMore()} style={{ width: "100%" }}>
                加载更多 (还有 {treeTotal - treeLoaded} 条)
              </button>
            )}
            {!loading && !treeHasMore && treeTotal > 0 && tree.length > 0 && (
              <div className="empty">已显示全部 {treeTotal} 条记忆</div>
            )}
          </div>
        </section>
        <section>
          <h2><Sparkles size={16} /> 记忆整理（curator）</h2>
          {curatorStats && curatorStats.status === "ok" ? (
            <div className="panel" style={{ marginBottom: 12 }}>
              <div className="flex-between" style={{ marginBottom: 8 }}>
                <span><Activity size={14} /> 健康度</span>
                <button className="btn-sm" onClick={refreshCuratorStats}>刷新</button>
              </div>
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8, fontSize: 13 }}>
                <div>活跃节点：<strong>{curatorStats.active_nodes ?? 0}</strong></div>
                <div>已归档：<strong>{curatorStats.archived_nodes ?? 0}</strong></div>
                <div>总节点：<strong>{curatorStats.total_nodes ?? 0}</strong></div>
                <div>上次整理：
                  <strong>{curatorStats.last_run_at ? new Date(curatorStats.last_run_at * 1000).toLocaleString() : "从未"}</strong>
                </div>
              </div>
              {curatorStats.by_type && curatorStats.by_type.length > 0 && (
                <details style={{ marginTop: 8, fontSize: 12 }}>
                  <summary>按类型分布</summary>
                  <div className="list" style={{ marginTop: 4 }}>
                    {curatorStats.by_type.map((t) => (
                      <div key={t.type} className="flex-between" style={{ padding: "2px 0" }}>
                        <span>{t.type}</span><span className="badge">{t.c}</span>
                      </div>
                    ))}
                  </div>
                </details>
              )}
            </div>
          ) : null}
          <button
            onClick={runCurator}
            disabled={curatorRunning}
            style={{ width: "100%" }}
            title="合并重复、衰减冷记忆、清理已归档"
          >
            <Sparkles size={14} /> {curatorRunning ? "整理中…" : "立即整理记忆"}
          </button>
          {curatorReport && curatorReport.status !== "unavailable" && (
            <div className="panel" style={{ marginTop: 12 }}>
              <strong><Archive size={14} /> 本次整理报告</strong>
              <div style={{ fontSize: 12, marginTop: 6, display: "grid", gap: 4 }}>
                <div>合并重复：<strong>{curatorReport.steps?.consolidate_duplicates?.merged ?? 0}</strong> 对</div>
                <div>压缩旧会话：<strong>{curatorReport.steps?.compress?.groups_compressed ?? 0}</strong> 组</div>
                <div>归档冷记忆：<strong>{curatorReport.steps?.decay?.archived ?? 0}</strong> 条</div>
                <div>清理已归档：<strong>{curatorReport.steps?.prune?.deleted ?? 0}</strong> 条</div>
                <div style={{ opacity: 0.6 }}>耗时 {curatorReport.elapsed_ms ?? 0} ms</div>
              </div>
            </div>
          )}
          {curatorReport?.status === "unavailable" && (
            <div className="monitor-error" style={{ marginTop: 8 }}>curator 未初始化</div>
          )}
        </section>
        <section>
          <h2><Plus size={16} /> 写入 / 导入</h2>
          <form className="stack" onSubmit={onAdd}>
            <textarea value={content} onChange={(event) => setContent(event.target.value)} placeholder="写入一条知识，或粘贴要同步导入的 HTML/文本" />
            <button><Plus size={16} /> 写入记忆</button>
          </form>
          <form className="stack" onSubmit={onImport}>
            <input value={service} onChange={(event) => setService(event.target.value)} placeholder="同步源名称，如 gmail/notion/manual" />
            <button><UploadCloud size={16} /> 作为同步源导入</button>
          </form>
          {syncStatus ? <pre className="editor small-editor">{JSON.stringify(syncStatus, null, 2)}</pre> : null}
        </section>
      </div>
    </section>
  );
}
