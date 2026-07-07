import { AlertTriangle, Check, ShieldCheck, X } from "lucide-react";
import type { ChatMessage } from "../../stores/chatStore";

export function AssistantMetaBadges({
  message,
  suppressTaskStatus = false,
}: {
  message: ChatMessage;
  suppressTaskStatus?: boolean;
}) {
  const showTaskRunStatus = Boolean(
    !suppressTaskStatus
      && message.taskRun
      && message.taskRun.kind !== "chat"
      && message.taskRun.status !== "answered",
  );
  return (
    <>
      {showTaskRunStatus && message.taskRun && (
        <TaskRunStatusBadge taskRun={message.taskRun} />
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
