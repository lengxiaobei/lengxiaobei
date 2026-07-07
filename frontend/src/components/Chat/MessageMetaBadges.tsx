import { AlertTriangle, Check, ShieldCheck, X, Zap } from "lucide-react";
import type { ChatMessage } from "../../stores/chatStore";
import { taskEvidenceSummary } from "./TaskEvidencePanel";
import { humanOutcomeReason, taskStatusLabel } from "./TaskOutcomePanel";
import { normalizeTaskStatus, uniqueStrings } from "./taskResultUtils";

export function AssistantMetaBadges({
  message,
  showMetaStats,
  suppressTaskStatus = false,
}: {
  message: ChatMessage;
  showMetaStats: boolean;
  suppressTaskStatus?: boolean;
}) {
  const hasToolCalls = (message.toolCalls?.length ?? 0) > 0;
  const taskStatus = message.taskAssessment
    ? normalizeTaskStatus(message.taskAssessment.status || "unknown", message.text)
    : "";
  const showTaskRunStatus = Boolean(
    !suppressTaskStatus
      && message.taskRun
      && message.taskRun.kind !== "chat"
      && message.taskRun.status !== "answered",
  );
  const showTaskStatus = Boolean(
    !suppressTaskStatus
      && !showTaskRunStatus
      && message.taskAssessment
      && taskStatus !== "answered"
      && message.taskContract?.kind !== "chat",
  );
  return (
    <>
      {showTaskRunStatus && message.taskRun && (
        <TaskRunStatusBadge taskRun={message.taskRun} />
      )}
      {showTaskStatus && message.taskAssessment && (
        <TaskStatusBadge assessment={message.taskAssessment} messageText={message.text} />
      )}
      {showMetaStats && hasToolCalls && (
        <span className="msg-stat">
          <Zap size={11} />
          已处理
        </span>
      )}
    </>
  );
}

function TaskRunStatusBadge({
  taskRun,
}: {
  taskRun: NonNullable<ChatMessage["taskRun"]>;
}) {
  const tone = taskRun.presentation?.tone || taskRunStatusTone(taskRun.status || "unknown");
  const label = taskRun.presentation?.status_label || taskRunStatusLabel(taskRun.status || "unknown");
  const evidence = taskRun.presentation?.evidence_summary?.slice(0, 2).join("；") || "";
  const detail = taskRun.presentation?.detail || taskRun.failure?.summary || taskRun.verification?.summary || "";
  return (
    <span
      className={`task-badge task-badge-${taskRunToneClass(tone)}`}
      title={[detail, evidence].filter(Boolean).join("｜")}
    >
      {taskRunStatusIcon(tone, taskRun.status)}
      {label}
    </span>
  );
}

function TaskStatusBadge({
  assessment,
  messageText,
}: {
  assessment: NonNullable<ChatMessage["taskAssessment"]>;
  messageText: string;
}) {
  const status = normalizeTaskStatus(assessment.status || "unknown", messageText);
  const summary = taskEvidenceSummary(assessment);
  return (
    <span
      className={`task-badge task-badge-${taskStatusTone(status)}`}
      title={`${taskStatusTitle(status, assessment)}${summary ? `｜${summary}` : ""}`}
    >
      {taskStatusIcon(status, assessment)}
      {taskStatusLabel(status, assessment)}
    </span>
  );
}

function taskRunToneClass(tone: string): string {
  if (tone === "ok") return "ok";
  if (tone === "warn") return "warn";
  if (tone === "error") return "error";
  return "muted";
}

function taskRunStatusTone(status: string): string {
  if (status === "completed" || status === "answered") return "ok";
  if (status === "completed_unverified") return "warn";
  if (status === "blocked" || status === "failed" || status === "cancelled") return "error";
  return "muted";
}

function taskRunStatusLabel(status: string): string {
  if (status === "completed") return "已完成";
  if (status === "completed_unverified") return "待检查";
  if (status === "blocked") return "需要下一步";
  if (status === "failed") return "没跑通";
  if (status === "cancelled") return "已取消";
  if (status === "running") return "执行中";
  if (status === "planned") return "已计划";
  return "待确认";
}

function taskRunStatusIcon(tone: string, status: string) {
  if (tone === "ok") return <Check size={11} />;
  if (tone === "warn" || status === "completed_unverified") return <ShieldCheck size={11} />;
  if (tone === "error") return <X size={11} />;
  return <AlertTriangle size={11} />;
}

function taskStatusTone(status: string): string {
  if (status === "completed" || status === "answered") return "ok";
  if (status === "completed_unverified") return "warn";
  if (status === "stalled" || status === "blocked") return "error";
  return "muted";
}

function taskStatusIcon(status: string, assessment?: NonNullable<ChatMessage["taskAssessment"]>) {
  if (status === "completed" || status === "answered") return <Check size={11} />;
  if (status === "completed_unverified") return <ShieldCheck size={11} />;
  if (status === "incomplete") return <AlertTriangle size={11} />;
  if (status === "blocked" || status === "stalled") return <X size={11} />;
  return assessment?.productive ? <Check size={11} /> : <X size={11} />;
}

function taskStatusTitle(status: string, assessment: NonNullable<ChatMessage["taskAssessment"]>): string {
  const failures = uniqueStrings(assessment.evidence?.failures ?? []);
  if (status === "completed") return "这轮已经完成，细节可以按需查看。";
  if (status === "answered") return "这轮是直接回答，没有要求外部动作。";
  return humanOutcomeReason(assessment.reason, status, failures);
}
