import { Activity, BookOpen, CheckCircle2, Clock, Network, Play, Route, ShieldCheck, XCircle, Zap } from "lucide-react";
import { useEffect, useState } from "react";
import { useAutonomyStore } from "../stores/autonomyStore";

type LastRun = Record<string, unknown>;

export function AutonomyPage() {
  const { goals, run_count, last_run, audit, loading, error, load, tick } = useAutonomyStore();
  const [tickResult, setTickResult] = useState<string | null>(null);

  useEffect(() => {
    load().catch(() => undefined);
  }, [load]);

  async function runTick() {
    setTickResult(null);
    const ok = await tick();
    setTickResult(ok ? "ok" : "fail");
    setTimeout(() => setTickResult(null), 4000);
  }

  const lr = last_run as LastRun | undefined;
  const lrGoal = (lr?.goal || {}) as Record<string, unknown>;
  const lrLearning = (lr?.learning || []) as unknown[];
  const lrChecks = (lr?.checks || {}) as Record<string, unknown>;
  const lrSkill = (lr?.draft_skill || {}) as Record<string, unknown>;
  const lrExecs = (lr?.skill_executions || []) as unknown[];
  const lrPromoted = (lr?.skills_promoted || []) as unknown[];
  const lrDemoted = (lr?.skills_demoted || []) as unknown[];
  const lrElapsed = Number(lr?.elapsed_ms || 0);
  const learningOk = lrLearning.filter((l: unknown) => (l as Record<string, unknown>)?.ok).length;
  const checksOk = !!lrChecks?.ok;

  return (
    <section className="page autonomy-page">
      <header>
        <div>
          <h1>自治中枢</h1>
          <p>目标 · 学习 · 执行 · 验证 · 进化</p>
        </div>
        <button className="ghost-button" onClick={runTick} disabled={loading} title="手动运行一轮自治循环">
          <Play size={16} />
          <span>{loading ? "运行中…" : "运行一轮"}</span>
        </button>
        {tickResult && (
          <span style={{ fontSize: 13, color: tickResult === "ok" ? "#8fffd7" : "#ff6b6b" }}>
            {tickResult === "ok" ? "✓ 完成" : "✗ 失败"}
          </span>
        )}
        {error ? <span style={{ fontSize: 13, color: "#ff6b6b" }}>{error}</span> : null}
      </header>

      <div className="metric-grid">
        <div><span>累计运行</span><strong>{run_count}</strong></div>
        <div><span>活跃目标</span><strong>{goals.filter(g => g.status !== "done").length}</strong></div>
        <div><span>最近状态</span><strong className="fit-text">{lr ? String(lr.status || "—") : "未运行"}</strong></div>
        <div><span>耗时</span><strong>{lr ? `${(lrElapsed / 1000).toFixed(1)}s` : "—"}</strong></div>
      </div>

      {/* 最近一轮详情 */}
      {lr && (
        <section style={{ marginBottom: 16 }}>
          <h2><Activity size={16} /> 最近一轮</h2>
          <div className="row">
            <div className="row-title">
              <strong>{String(lrGoal.title || lrGoal.id || "—")}</strong>
              <span>{String(lrGoal.reference || "")}</span>
            </div>
            <div style={{ display: "flex", gap: 16, flexWrap: "wrap", fontSize: 13, marginTop: 6 }}>
              <span>{checksOk ? <CheckCircle2 size={14} style={{ color: "#8fffd7" }} /> : <XCircle size={14} style={{ color: "#ff6b6b" }} />} 检查{checksOk ? "通过" : "未通过"}</span>
              <span><BookOpen size={14} /> 学习 {learningOk}/{lrLearning.length} 条</span>
              <span><Clock size={14} /> {(lrElapsed / 1000).toFixed(1)}s</span>
              <span><Zap size={14} /> 执行 {lrExecs.length} 个技能</span>
              {lrSkill.name ? <span>草稿: {String(lrSkill.name)}</span> : null}
            </div>
            {(lrPromoted.length > 0 || lrDemoted.length > 0) && (
              <div style={{ display: "flex", gap: 12, flexWrap: "wrap", fontSize: 12, marginTop: 6 }}>
                {lrPromoted.length > 0 && (
                  <span style={{ color: "#8fffd7" }}>↑ 晋升: {(lrPromoted as string[]).join(", ")}</span>
                )}
                {lrDemoted.length > 0 && (
                  <span style={{ color: "#ff6b6b" }}>↓ 降权: {(lrDemoted as string[]).join(", ")}</span>
                )}
              </div>
            )}
          </div>
        </section>
      )}

      <div className="split">
        {/* 目标路线图 */}
        <section>
          <h2><Route size={16} /> 目标</h2>
          <div className="list scroll-list">
            {goals.sort((a, b) => a.priority - b.priority).map((goal) => (
              <article className="row" key={goal.id}>
                <div className="row-title">
                  <strong>{goal.title}</strong>
                  <span className={`badge badge-${goal.status === "in_progress" ? "approved" : "pending"}`}>{goal.status}</span>
                </div>
                <p style={{ fontSize: 12, margin: "4px 0" }}>{goal.objective}</p>
                {goal.next_actions && goal.next_actions.length > 0 && (
                  <div style={{ fontSize: 11, color: "#8ba8b8", margin: "4px 0" }}>
                    下一步: {goal.next_actions[0]}
                  </div>
                )}
                <small>优先级 {goal.priority} · 尝试 {goal.attempts} 次</small>
              </article>
            ))}
          </div>
        </section>

        {/* 审计日志 */}
        <section>
          <h2><ShieldCheck size={16} /> 审计日志</h2>
          <div className="list scroll-list">
            {audit.map((event, i) => {
              const p = event.payload || {};
              const goalId = String((p.goal as Record<string, unknown>)?.id || (p as Record<string, unknown>).reason || "");
              const checksInfo = p.checks as Record<string, unknown> | undefined;
              return (
                <article className="row" key={`${event.type}-${event.ts}-${i}`}>
                  <div className="row-title">
                    <strong style={{ fontSize: 12 }}>{event.type}</strong>
                    <span style={{ fontSize: 11 }}>{new Date(event.ts * 1000).toLocaleTimeString()}</span>
                  </div>
                  {goalId && <small>{goalId}</small>}
                  {checksInfo && <small>检查: {checksInfo.ok ? "✓" : "✗"}</small>}
                </article>
              );
            })}
          </div>
        </section>
      </div>
    </section>
  );
}
