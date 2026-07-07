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
  const showTaskStatus = Boolean(
    !suppressTaskStatus
      && message.taskAssessment
      && taskStatus !== "answered"
      && message.taskContract?.kind !== "chat",
  );
  return (
    <>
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
