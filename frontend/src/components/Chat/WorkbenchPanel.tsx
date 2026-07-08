import { Activity, AlertTriangle, Bot, CheckCircle2, FileText, FolderOpen, ListChecks, Search, Terminal } from "lucide-react";
import type { ChatMessage, SessionSummary } from "../../stores/chatStore";

type SendOptions = {
  displayText?: string;
};

export function WorkbenchPanel({
  activeSession,
  sending,
  elapsed,
  modelUsable,
  draft,
  latestTaskMessage,
  latestUserText,
  onSend,
}: {
  activeSession: SessionSummary | undefined;
  sending: boolean;
  elapsed: number;
  modelUsable: boolean;
  draft: ChatMessage | null;
  latestTaskMessage: ChatMessage | null;
  latestUserText: string;
  onSend: (text: string, options?: SendOptions) => Promise<void>;
}) {
  const streaming = draft?.streaming;
  const taskRun = streaming?.taskRun || latestTaskMessage?.taskRun;
  const completedSteps = streaming?.completedSteps || 0;
  const progressLabel = streaming?.progress?.label || streaming?.progress?.detail || "";
  const objective = taskRun?.objective || latestUserText || activeSession?.name || "等待新任务";
  const statusLabel = sending ? `执行 ${elapsed}s` : taskRun ? workbenchTaskStatusLabel(taskRun) : modelUsable ? "可以派活" : "模型检查中";
  return (
    <aside className="assistant-workbench">
      <section className="assistant-core">
        <div className={`assistant-status-icon assistant-status-icon-large ${sending ? "assistant-status-icon-busy" : ""}`}>
          <Bot size={24} />
        </div>
        <span>{statusLabel}</span>
        <strong>冷小北工作台</strong>
      </section>

      <section className="workbench-section">
        <div className="workbench-section-head">
          <Activity size={14} />
          <span>当前</span>
        </div>
        <p>{activeSession ? activeSession.name : "新任务"}</p>
        <small>{activeSession ? `${activeSession.message_count} 条上下文` : "等待你下第一条指令"}</small>
      </section>

      {(sending || taskRun) && (
        <section className="workbench-section mission-live">
          <div className="workbench-section-head">
            <ListChecks size={14} />
            <span>{sending ? "正在执行" : "最近交付"}</span>
          </div>
          <strong className="mission-objective">{compactMissionText(objective)}</strong>
          {sending && (
            <p>{progressLabel ? compactMissionText(progressLabel) : "已经接到任务，正在推进。"}</p>
          )}
          <MissionStepper
            sending={sending}
            completedSteps={completedSteps}
            hasTaskRun={!!taskRun}
            hasArtifacts={!!taskRun?.artifacts?.length}
            verified={isTaskRunVerified(taskRun)}
          />
        </section>
      )}

      {taskRun && (
        <section className="workbench-section mission-delivery">
          <div className="workbench-section-head">
            <CheckCircle2 size={14} />
            <span>交付</span>
          </div>
          <div className={`delivery-status delivery-status-${workbenchDeliveryTone(taskRun)}`}>
            <strong>{workbenchDeliveryHeadline(taskRun)}</strong>
            <span>{workbenchDeliveryDetail(taskRun)}</span>
          </div>
          <WorkbenchEvidence taskRun={taskRun} />
          <WorkbenchFailureSummary taskRun={taskRun} />
          <WorkbenchNextActions taskRun={taskRun} onSend={onSend} />
        </section>
      )}

      {!sending && !taskRun && (
        <section className="workbench-section">
          <div className="workbench-section-head">
            <Terminal size={14} />
            <span>快速派活</span>
          </div>
          <div className="mission-buttons">
            <button
              type="button"
              onClick={() => void onSend(
                "把当前项目当成产品看, 找出最影响用户体感的 3 个问题, 按优先级给改造方案",
                { displayText: "产品体检" },
              )}
            >
              <FolderOpen size={13} />
              <span>产品体检</span>
            </button>
            <button
              type="button"
              onClick={() => void onSend(
                "帮我启动并检查冷小北本地应用, 如果页面不对就直接指出哪里不对",
                { displayText: "启动检查" },
              )}
            >
              <Activity size={13} />
              <span>启动检查</span>
            </button>
            <button
              type="button"
              onClick={() => void onSend(
                "跑一次前后端核心路径检查, 只保留能复现的失败和下一步修复建议",
                { displayText: "核心路径检查" },
              )}
            >
              <Search size={13} />
              <span>核心路径检查</span>
            </button>
          </div>
        </section>
      )}
    </aside>
  );
}

function MissionStepper({
  sending,
  completedSteps,
  hasTaskRun,
  hasArtifacts,
  verified,
}: {
  sending: boolean;
  completedSteps: number;
  hasTaskRun: boolean;
  hasArtifacts: boolean;
  verified: boolean;
}) {
  const steps = [
    { label: "接收任务", done: true },
    { label: completedSteps > 0 ? `执行 ${completedSteps} 步` : "开始执行", done: completedSteps > 0 },
    { label: "形成结果", done: hasTaskRun || !sending },
    { label: hasArtifacts ? "产物已记录" : verified ? "检查已记录" : "等待交付", done: hasArtifacts || verified },
  ];
  return (
    <div className="mission-stepper">
      {steps.map((step, index) => (
        <div
          key={step.label}
          className={`mission-step ${step.done ? "mission-step-done" : ""} ${sending && !step.done && index <= 2 ? "mission-step-active" : ""}`}
        >
          <span>{index + 1}</span>
          <strong>{step.label}</strong>
        </div>
      ))}
    </div>
  );
}

function WorkbenchEvidence({ taskRun }: { taskRun: NonNullable<ChatMessage["taskRun"]> }) {
  const artifacts = taskRun.artifacts || [];
  const changed = uniqueWorkbenchItems([
    ...(taskRun.evidence?.files_changed || []),
    ...(taskRun.evidence?.artifacts || []),
    ...artifacts.map((item) => item.path),
  ]).slice(0, 4);
  const checks = uniqueWorkbenchItems([
    ...(taskRun.verification?.checks || []),
    ...(taskRun.evidence?.verification || []),
  ]).slice(0, 3);
  const actions = uniqueWorkbenchItems(
    (taskRun.actions || [])
      .map((item) => typeof item.label === "string" ? item.label : "")
      .filter(Boolean),
  ).slice(0, 3);
  if (!artifacts.length && !changed.length && !checks.length && !actions.length) return null;
  return (
    <div className="workbench-evidence">
      {artifacts.slice(0, 3).map((artifact) => (
        <div key={`artifact-${artifact.path}`} className="workbench-evidence-row">
          <FileText size={12} />
          <span>{artifact.label || shortWorkbenchPath(artifact.path)}</span>
        </div>
      ))}
      {!artifacts.length && changed.map((path) => (
        <div key={`changed-${path}`} className="workbench-evidence-row">
          <FileText size={12} />
          <span>{shortWorkbenchPath(path)}</span>
        </div>
      ))}
      {checks.map((check) => (
        <div key={`check-${check}`} className="workbench-evidence-row">
          <CheckCircle2 size={12} />
          <span>{compactMissionText(check)}</span>
        </div>
      ))}
      {!checks.length && actions.map((action) => (
        <div key={`action-${action}`} className="workbench-evidence-row">
          <Activity size={12} />
          <span>{compactMissionText(action)}</span>
        </div>
      ))}
    </div>
  );
}

function WorkbenchFailureSummary({ taskRun }: { taskRun: NonNullable<ChatMessage["taskRun"]> }) {
  const shouldShow = Boolean(taskRun.failure)
    || taskRun.presentation?.tone === "error"
    || taskRun.status === "completed_unverified";
  if (!shouldShow) return null;
  const reason = taskRun.presentation?.detail || "这轮没有形成可确认的结果。";
  const nextStep = taskRun.presentation?.next_step || "把目标拆成更小一步，重新执行并留下验证记录。";
  return (
    <div className="workbench-failure-summary">
      <div>
        <AlertTriangle size={12} />
        <span>原因</span>
        <strong>{compactMissionText(reason)}</strong>
      </div>
      <div>
        <ListChecks size={12} />
        <span>下一步</span>
        <strong>{compactMissionText(nextStep)}</strong>
      </div>
    </div>
  );
}

function WorkbenchNextActions({
  taskRun,
  onSend,
}: {
  taskRun: NonNullable<ChatMessage["taskRun"]>;
  onSend: (text: string, options?: SendOptions) => Promise<void>;
}) {
  const next = (taskRun.next_actions || []).slice(0, 3);
  if (!next.length) return null;
  return (
    <div className="workbench-next-actions">
      {next.map((action, index) => {
        const label = action.label || action.id || `继续 ${index + 1}`;
        const path = action.path || "";
        return (
          <button
            key={`${label}-${path}-${index}`}
            type="button"
            onClick={() => void onSend(
              buildFollowupPrompt(taskRun, label, path),
              { displayText: buildWorkbenchFollowupDisplayText(label, path) },
            )}
          >
            <span>{label}</span>
            {path && <small>{shortWorkbenchPath(path)}</small>}
          </button>
        );
      })}
    </div>
  );
}

function buildWorkbenchFollowupDisplayText(label: string, path: string): string {
  const target = path ? shortWorkbenchPath(path) : "";
  return target ? `${label}：${target}` : label;
}

function workbenchStatusLabel(status: string | undefined): string {
  const labels: Record<string, string> = {
    completed: "已完成",
    completed_unverified: "待检查",
    blocked: "卡住了",
    failed: "没跑通",
    incomplete: "没做完整",
    stalled: "没有执行",
    answered: "已回答",
  };
  return labels[String(status || "")] || "结果已记录";
}

function workbenchTaskStatusLabel(taskRun: NonNullable<ChatMessage["taskRun"]>): string {
  return taskRun.presentation?.status_label || workbenchStatusLabel(taskRun.status);
}

function workbenchDeliveryHeadline(taskRun: NonNullable<ChatMessage["taskRun"]>): string {
  return taskRun.presentation?.headline || workbenchStatusLabel(taskRun.status);
}

function workbenchDeliveryDetail(taskRun: NonNullable<ChatMessage["taskRun"]>): string {
  return taskRun.presentation?.detail || "结果已记录在当前会话。";
}

function workbenchDeliveryTone(taskRun: NonNullable<ChatMessage["taskRun"]>): "ok" | "warn" | "error" {
  const tone = taskRun.presentation?.tone;
  if (tone === "ok" || tone === "warn" || tone === "error") return tone;
  return fallbackDeliveryTone(taskRun.status);
}

function fallbackDeliveryTone(status: string | undefined): "ok" | "warn" | "error" {
  if (status === "completed" || status === "answered") return "ok";
  if (status === "completed_unverified" || status === "incomplete") return "warn";
  return "error";
}

function isTaskRunVerified(taskRun?: ChatMessage["taskRun"]): boolean {
  if (!taskRun) return false;
  return taskRun.verification?.status === "passed"
    || Boolean(taskRun.verification?.checks?.length)
    || Boolean(taskRun.evidence?.verification?.length);
}

function uniqueWorkbenchItems(items: Array<string | null | undefined>): string[] {
  const seen = new Set<string>();
  const result: string[] = [];
  for (const item of items) {
    const value = String(item || "").trim();
    if (!value || seen.has(value)) continue;
    seen.add(value);
    result.push(value);
  }
  return result;
}

function compactMissionText(value: string): string {
  const compact = String(value || "").replace(/\s+/g, " ").trim();
  if (compact.length <= 72) return compact;
  return `${compact.slice(0, 71)}...`;
}

function shortWorkbenchPath(path: string): string {
  const normalized = String(path || "").replace(/\\/g, "/");
  const parts = normalized.split("/").filter(Boolean);
  if (parts.length <= 3) return normalized;
  return `.../${parts.slice(-2).join("/")}`;
}

function buildFollowupPrompt(
  taskRun: NonNullable<ChatMessage["taskRun"]>,
  label: string,
  path: string,
): string {
  const lines = [
    `继续处理上一次任务：${taskRun.objective || "当前任务"}`,
    `下一步：${label}`,
  ];
  if (path) lines.push(`目标路径：${path}`);
  lines.push("直接执行，不要写长解释。");
  return lines.join("\n");
}
