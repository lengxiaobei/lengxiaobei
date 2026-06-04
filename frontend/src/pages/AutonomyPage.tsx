import { Activity, AlertTriangle, BookOpen, CheckCircle2, Clock, Network, Pause, Play, Route, ShieldCheck, Square, TrendingUp, XCircle, Zap } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useAutonomyStore } from "../stores/autonomyStore";

type LastRun = Record<string, unknown>;

export function AutonomyPage() {
  const { goals, run_count, last_run, audit, loading, error, paused, load, tick, pause, resume, completeGoal, abandonGoal, pauseGoal, resumeGoal, resetBudget } = useAutonomyStore();
  const [tickResult, setTickResult] = useState<string | null>(null);

  // Roll up impact across all goals so the user can see at a glance
  // whether autonomy is producing real work or just spinning.
  const impact = useMemo(() => {
    let productive = 0, real = 0, selfRefs = 0, testsAdded = 0;
    let stalledCount = 0, autoPausedCount = 0;
    for (const g of goals) {
      const s = g.impact_summary;
      if (!s) continue;
      productive += s.productive_ticks;
      real += s.real_code_changes;
      selfRefs += s.self_ref_changes;
      testsAdded += s.tests_added_total;
      if (s.stalled) stalledCount += 1;
      if (g.status === "auto_paused") autoPausedCount += 1;
    }
    return { productive, real, selfRefs, testsAdded, stalledCount, autoPausedCount };
  }, [goals]);

  useEffect(() => {
    load().catch(() => undefined);
  }, [load]);

  async function runTick() {
    setTickResult(null);
    const ok = await tick();
    setTickResult(ok ? "ok" : "fail");
    setTimeout(() => setTickResult(null), 4000);
  }

  async function togglePause() {
    if (paused) {
      await resume();
    } else {
      await pause();
    }
  }

  async function handleGoalAction(
    action: "complete" | "abandon" | "pause" | "resume",
    goalId: string,
    hasEvidence = true
  ) {
    if (action === "complete") {
      if (!hasEvidence) {
        const forced = window.confirm("这个目标没有真实产出证据。要强制标记完成吗？如果只是停止推进，建议点「放弃」。");
        if (!forced) return;
        await completeGoal(goalId, true);
        return;
      }
      await completeGoal(goalId);
    } else if (action === "abandon") {
      const reason = window.prompt("放弃原因（会写入审计记录）", "目标已停滞，停止继续消耗预算");
      if (reason === null) return;
      await abandonGoal(goalId, reason || "Abandoned from console");
    } else if (action === "pause") {
      await pauseGoal(goalId);
    } else {
      await resumeGoal(goalId);
    }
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
        <button
          className="ghost-button"
          onClick={togglePause}
          title={paused ? "恢复自治循环" : "暂停自治循环（保留目标状态）"}
          style={paused ? { borderColor: "#ff6b6b", color: "#ff6b6b" } : undefined}
        >
          {paused ? <Play size={16} /> : <Pause size={16} />}
          <span>{paused ? "已暂停" : "运行中"}</span>
        </button>
        <button
          className="ghost-button"
          onClick={() => resetBudget().then(() => load())}
          title="重置每日预算计数器（仅在超额时使用）"
        >
          <Square size={16} />
          <span>重置预算</span>
        </button>
        <button className="ghost-button" onClick={runTick} disabled={loading || paused} title={paused ? "已暂停，请先恢复" : "手动运行一轮自治循环"}>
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
        <div><span>活跃目标</span><strong>{goals.filter(g => !["completed", "auto_paused", "paused", "abandoned"].includes(g.status)).length}</strong></div>
        <div><span>最近状态</span><strong className="fit-text">{lr ? String(lr.status || "—") : "未运行"}</strong></div>
        <div><span>耗时</span><strong>{lr ? `${(lrElapsed / 1000).toFixed(1)}s` : "—"}</strong></div>
      </div>

      {/* 真实产出仪表盘：把"是否在空转"摆在最显眼的位置 */}
      <section className="impact-dashboard" style={{ marginBottom: 16 }}>
        <h2><TrendingUp size={16} /> 真实产出</h2>
        <div className="metric-grid" style={{ gridTemplateColumns: "repeat(6, 1fr)" }}>
          <div>
            <span>有效轮次</span>
            <strong style={{ color: impact.productive > 0 ? "#8fffd7" : "#8ba8b8" }}>
              {impact.productive}
            </strong>
          </div>
          <div>
            <span>真实改文件</span>
            <strong style={{ color: impact.real > 0 ? "#8fffd7" : "#8ba8b8" }}>
              {impact.real}
            </strong>
          </div>
          <div>
            <span>新增测试</span>
            <strong style={{ color: impact.testsAdded > 0 ? "#8fffd7" : "#8ba8b8" }}>
              {impact.testsAdded}
            </strong>
          </div>
          <div>
            <span>自我引用</span>
            <strong style={{ color: impact.selfRefs > 0 ? "#ff9d4d" : "#8ba8b8" }}>
              {impact.selfRefs}
            </strong>
          </div>
          <div>
            <span>卡死目标</span>
            <strong style={{ color: impact.stalledCount > 0 ? "#ff6b6b" : "#8ba8b8" }}>
              {impact.stalledCount}
            </strong>
          </div>
          <div>
            <span>已自动暂停</span>
            <strong style={{ color: impact.autoPausedCount > 0 ? "#ff9d4d" : "#8ba8b8" }}>
              {impact.autoPausedCount}
            </strong>
          </div>
        </div>
        {impact.stalledCount > 0 && (
          <div className="monitor-error" style={{ marginTop: 8, fontSize: 12 }}>
            <AlertTriangle size={12} style={{ display: "inline-block", marginRight: 4 }} />
            {impact.stalledCount} 个目标连续 5 轮无真实产出，已自动暂停以节省预算。
            检查任务是否需要重新定义，或者人工推进。
          </div>
        )}
      </section>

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
            {[...goals].sort((a, b) => a.priority - b.priority).map((goal) => {
              const s = goal.impact_summary;
              const statusBadge =
                goal.status === "completed" ? "ok" :
                goal.status === "in_progress" ? "approved" :
                ["auto_paused", "abandoned"].includes(goal.status) ? "rejected" :
                "pending";
              const isTerminal = ["completed", "abandoned"].includes(goal.status);
              const hasEvidence = !!s && (s.productive_ticks > 0 || s.real_code_changes > 0);
              return (
                <article className="row" key={goal.id}>
                  <div className="row-title">
                    <strong>{goal.title}</strong>
                    <span className={`badge badge-${statusBadge}`}>
                      {goal.status === "auto_paused" ? "已自动暂停" : goal.status === "abandoned" ? "已放弃" : goal.status}
                    </span>
                  </div>
                  <p style={{ fontSize: 12, margin: "4px 0" }}>{goal.objective}</p>
                  {goal.next_actions && goal.next_actions.length > 0 && (
                    <div style={{ fontSize: 11, color: "#8ba8b8", margin: "4px 0" }}>
                      下一步: {goal.next_actions[0]}
                    </div>
                  )}
                  <small>优先级 {goal.priority} · 尝试 {goal.attempts} 次</small>
                  {s && (
                    <div style={{ fontSize: 11, marginTop: 4, display: "flex", gap: 10, flexWrap: "wrap" }}>
                      <span style={{ color: s.productive_ticks > 0 ? "#8fffd7" : "#8ba8b8" }}>
                        有效 {s.productive_ticks}/{s.attempts}
                      </span>
                      <span style={{ color: s.tests_added_total > 0 ? "#8fffd7" : "#8ba8b8" }}>
                        新增测试 {s.tests_added_total}
                      </span>
                      <span style={{ color: s.real_code_changes > 0 ? "#8fffd7" : "#8ba8b8" }}>
                        真实改动 {s.real_code_changes}
                      </span>
                      <span style={{ color: s.self_ref_changes > 0 ? "#ff9d4d" : "#8ba8b8" }}>
                        自我引用 {s.self_ref_changes}
                      </span>
                      {s.stalled && (
                        <span style={{ color: "#ff6b6b" }}>
                          <AlertTriangle size={10} style={{ display: "inline-block", marginRight: 2 }} />卡死
                        </span>
                      )}
                    </div>
                  )}
                  {!isTerminal && (
                    <div style={{ display: "flex", gap: 6, marginTop: 6 }}>
                      {!["paused", "auto_paused"].includes(goal.status) && (
                        <button
                          className="btn-sm"
                          onClick={() => handleGoalAction("pause", goal.id)}
                          title="暂停此目标（不影响其他目标）"
                        >
                          <Pause size={12} /> 暂停
                        </button>
                      )}
                      {["paused", "auto_paused"].includes(goal.status) && (
                        <button
                          className="btn-sm"
                          onClick={() => handleGoalAction("resume", goal.id)}
                          title="恢复此目标"
                        >
                          <Play size={12} /> 恢复
                        </button>
                      )}
                      <button
                        className="btn-sm"
                        onClick={() => handleGoalAction("complete", goal.id, hasEvidence)}
                        title={hasEvidence ? "手动标记为完成" : "无真实产出证据；点击后可选择强制完成"}
                        style={{ color: "#8fffd7" }}
                      >
                        <CheckCircle2 size={12} /> 完成
                      </button>
                      <button
                        className="btn-sm"
                        onClick={() => handleGoalAction("abandon", goal.id)}
                        title="放弃此目标并保留审计记录"
                        style={{ color: "#ff9d4d" }}
                      >
                        <XCircle size={12} /> 放弃
                      </button>
                    </div>
                  )}
                </article>
              );
            })}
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
