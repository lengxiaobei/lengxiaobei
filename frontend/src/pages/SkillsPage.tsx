import { Check, CheckCircle2, Play, Plus, X, TrendingDown, AlertTriangle, Code2, FileText, Zap } from "lucide-react";
import { FormEvent, useEffect, useState, useCallback } from "react";
import { apiJson } from "../api/client";
import { useSkillStore } from "../stores/skillStore";
import { useSystemStore } from "../stores/systemStore";

interface FailurePattern {
  id: string;
  pattern: string;
  tool: string;
  error_signature: string;
  occurrence_count: number;
  first_seen_at: number;
  last_seen_at: number;
  resolved: number;
  resolution?: string;
}

type FilterStatus = "all" | "pending" | "approved" | "rejected";

export function SkillsPage() {
  const { items, error, load, draft, approve, reject, execute } = useSkillStore();
  const setActiveTab = useSystemStore((s) => s.setActiveTab);
  const [name, setName] = useState("example_skill");
  const [trigger, setTrigger] = useState("当用户提出重复任务时");
  const [steps, setSteps] = useState("记录用户目标\n调用合适工具\n总结执行结果");
  const [lastResult, setLastResult] = useState<string>("");
  const [failurePatterns, setFailurePatterns] = useState<FailurePattern[]>([]);
  const [showPatterns, setShowPatterns] = useState(false);
  const [demoting, setDemoting] = useState(false);
  const [filter, setFilter] = useState<FilterStatus>("all");
  const [executing, setExecuting] = useState<string | null>(null);

  useEffect(() => {
    load().catch(() => undefined);
  }, [load]);

  const loadFailurePatterns = useCallback(async () => {
    try {
      const apiBase = useSystemStore.getState().apiBase;
      const data = await apiJson<{ items?: FailurePattern[] }>("/api/skills/failure-patterns?min_occurrences=1", undefined, apiBase);
      setFailurePatterns(data.items || []);
    } catch (err) {
      setLastResult(`失败模式加载失败: ${err instanceof Error ? err.message : String(err)}`);
    }
  }, []);

  useEffect(() => {
    if (showPatterns) loadFailurePatterns();
  }, [showPatterns, loadFailurePatterns]);

  async function onDraft(event: FormEvent) {
    event.preventDefault();
    await draft(name, trigger, steps).catch((err) => {
      setLastResult(`草稿创建失败: ${err instanceof Error ? err.message : String(err)}`);
    });
  }

  async function onAutoDemote() {
    setDemoting(true);
    try {
      const apiBase = useSystemStore.getState().apiBase;
      const data = await apiJson<{ count?: number; demoted?: string[] }>("/api/skills/auto-demote", { method: "POST" }, apiBase);
      const count = data.count || 0;
      if (count > 0) {
        setLastResult(`已降权 ${count} 个低质量技能: ${(data.demoted || []).join(", ")}`);
      } else {
        setLastResult("没有需要降权的技能");
      }
      await load();
    } catch {
      setLastResult("降权操作失败");
    }
    setDemoting(false);
  }

  const [bulkApproving, setBulkApproving] = useState(false);
  async function onBulkApprove(force: boolean = false) {
    setBulkApproving(true);
    try {
      const apiBase = useSystemStore.getState().apiBase;
      const endpoint = force ? "/api/skills/auto-approve-all" : "/api/skills/bulk-approve";
      const data = await apiJson<{ count?: number; approved?: string[]; skipped?: {name: string; reason: string}[] }>(endpoint, { method: "POST" }, apiBase);
      const count = data.count || 0;
      const skipped = data.skipped || [];
      if (count > 0) {
        setLastResult(`已批量审批 ${count} 个待审技能${skipped.length > 0 ? `，跳过 ${skipped.length} 个` : ""}`);
      } else if (skipped.length > 0) {
        setLastResult(`没有可审批的技能；${skipped.length} 个因质量门被跳过`);
      } else {
        setLastResult("没有待审批的技能");
      }
      await load();
    } catch (err) {
      setLastResult(`批量审批失败: ${err instanceof Error ? err.message : String(err)}`);
    }
    setBulkApproving(false);
  }

  async function runSkill(skillName: string) {
    setExecuting(skillName);
    try {
      const result = await execute(skillName);
      setLastResult(`执行完成\n${JSON.stringify(result, null, 2)}`);
    } catch (err) {
      setLastResult(`执行失败: ${err instanceof Error ? err.message : String(err)}`);
    }
    setExecuting(null);
  }

  function goToTrace() {
    setActiveTab("trace");
  }

  async function reviewSkill(action: "approve" | "reject", skillName: string) {
    try {
      if (action === "approve") {
        await approve(skillName);
        setLastResult(`已通过技能: ${skillName}`);
      } else {
        await reject(skillName);
        setLastResult(`已拒绝技能: ${skillName}`);
      }
    } catch (err) {
      setLastResult(`审核失败: ${err instanceof Error ? err.message : String(err)}`);
    }
  }

  const filtered = filter === "all" ? items : items.filter(s => s.status === filter);
  const pendingCount = items.filter(s => s.status === "pending").length;
  const approvedCount = items.filter(s => s.status === "approved").length;

  function getStepInfo(skill: typeof items[0]) {
    const steps = (skill.body?.steps || []) as unknown[];
    const executable = steps.filter(s => typeof s === "object" && s !== null && (s as Record<string, unknown>).tool).length;
    return { total: steps.length, executable, textOnly: steps.length - executable };
  }

  return (
    <section className="page skills-page">
      <header>
        <h1>技能管理</h1>
        <p>{items.length} 个技能 · {approvedCount} 已审核 · {pendingCount} 待审核</p>
      </header>
      {error ? <div className="monitor-error">{error}</div> : null}
      <div className="split">
        <section>
          <div className="flex-between" style={{ marginBottom: 12 }}>
            <div className="flex gap-6">
              {(["all", "pending", "approved", "rejected"] as FilterStatus[]).map(f => (
                <button
                  key={f}
                  className={`btn-sm ${filter === f ? "btn-active" : ""}`}
                  onClick={() => setFilter(f)}
                >
                  {f === "all" ? `全部 (${items.length})` :
                   f === "pending" ? `待审 (${pendingCount})` :
                   f === "approved" ? `已审 (${approvedCount})` : "拒绝"}
                </button>
              ))}
            </div>
            <div className="flex gap-6">
              <button className="btn-sm" onClick={() => setShowPatterns(!showPatterns)}>
                <AlertTriangle size={14} /> 失败模式 {failurePatterns.length > 0 && `(${failurePatterns.length})`}
              </button>
              <button className="btn-sm" onClick={onAutoDemote} disabled={demoting}>
                <TrendingDown size={14} /> {demoting ? "降权中..." : "自动降权"}
              </button>
              {pendingCount > 0 && (
                <>
                  <button className="btn-sm" onClick={() => onBulkApprove(false)} disabled={bulkApproving} title="按质量门批量审批">
                    <CheckCircle2 size={14} /> {bulkApproving ? "审批中..." : `批量审批 (${pendingCount})`}
                  </button>
                  <button className="btn-sm" onClick={() => onBulkApprove(true)} disabled={bulkApproving} title="跳过质量门强制全部通过" style={{ color: "#ff9d4d" }}>
                    <Zap size={14} /> 强制全部
                  </button>
                </>
              )}
            </div>
          </div>

          {showPatterns && (
            <div className="panel" style={{ marginBottom: 16 }}>
              <h3>失败模式库</h3>
              {failurePatterns.length === 0 ? (
                <div className="empty">暂无失败模式记录</div>
              ) : (
                <div className="list scroll-list" style={{ maxHeight: 200 }}>
                  {failurePatterns.map((p) => (
                    <div key={p.id} className="row" style={{ padding: 8 }}>
                      <div className="flex-between">
                        <strong style={{ fontSize: 13 }}>{p.tool}</strong>
                        <span className="badge">{p.occurrence_count}次</span>
                      </div>
                      <p style={{ margin: "4px 0", fontSize: 12, opacity: 0.7 }}>{p.error_signature}</p>
                      <small style={{ opacity: 0.5 }}>
                        最后出现: {new Date(p.last_seen_at * 1000).toLocaleString()}
                      </small>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          <div className="list scroll-list">
            {filtered.length === 0 && <div className="empty">暂无技能</div>}
            {filtered.map((skill) => {
              const stepInfo = getStepInfo(skill);
              return (
              <article className="row" key={skill.name}>
                <div className="flex-between">
                  <strong style={{ fontSize: 13 }}>{skill.name}</strong>
                  <div className="flex gap-6">
                    {stepInfo.executable > 0 ? (
                      <span className="badge" title="可执行步骤"><Code2 size={10} /> {stepInfo.executable}</span>
                    ) : (
                      <span className="badge badge-rejected" title="仅文本步骤，无法真正执行"><FileText size={10} /> 文本</span>
                    )}
                    {(skill.version ?? 0) > 1 && <span className="badge">v{skill.version}</span>}
                    <span className={`badge badge-${skill.status}`}>{skill.status}</span>
                  </div>
                </div>
                <p style={{ margin: "4px 0", fontSize: 12, opacity: 0.7 }}>{skill.trigger || "manual"}</p>
                <div className="flex-between" style={{ fontSize: 11, opacity: 0.5 }}>
                  <span>
                    使用 {skill.total_uses || 0} 次 · 成功 {skill.success_count || 0} · 失败 {skill.fail_count || 0}
                    {skill.success_rate !== undefined && skill.total_uses! > 0 && ` · ${skill.success_rate}%`}
                  </span>
                  {skill.source_run_id && (
                    <button className="link-btn" onClick={goToTrace}>来源轨迹</button>
                  )}
                </div>
                <div className="actions">
                  {skill.status === "pending" && (
                    <>
                      <button onClick={() => reviewSkill("approve", skill.name)}><Check size={15} /> 通过</button>
                      <button onClick={() => reviewSkill("reject", skill.name)}><X size={15} /> 拒绝</button>
                    </>
                  )}
                  <button
                    onClick={() => runSkill(skill.name)}
                    disabled={executing === skill.name}
                  >
                    <Play size={15} /> {executing === skill.name ? "运行中…" : "运行"}
                  </button>
                </div>
              </article>
              );
            })}
          </div>
        </section>
        <section>
          <h2>新建技能草稿</h2>
          <form className="stack" onSubmit={onDraft}>
            <input value={name} onChange={(event) => setName(event.target.value)} placeholder="技能名称" />
            <input value={trigger} onChange={(event) => setTrigger(event.target.value)} placeholder="触发条件" />
            <textarea value={steps} onChange={(event) => setSteps(event.target.value)} placeholder="执行步骤（每行一步）" rows={4} />
            <button><Plus size={16} /> 创建 pending 技能</button>
          </form>
          {lastResult && (
            <pre className="editor small-editor" style={{ marginTop: 12, whiteSpace: "pre-wrap", wordBreak: "break-all" }}>
              {lastResult}
            </pre>
          )}
        </section>
      </div>
    </section>
  );
}
