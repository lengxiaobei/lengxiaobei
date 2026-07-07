import { AlertTriangle, Brain, Check, RefreshCw, ShieldCheck, X, Zap } from "lucide-react";
import type { ChatMessage } from "../../stores/chatStore";
import { taskEvidenceSummary } from "./TaskEvidencePanel";
import { humanOutcomeReason, taskStatusLabel } from "./TaskOutcomePanel";
import { normalizeTaskStatus, uniqueStrings } from "./taskResultUtils";

export function AssistantMetaBadges({
  message,
  showPlanBadge,
  showTaskKindBadge,
  showMetaStats,
  suppressTaskStatus = false,
}: {
  message: ChatMessage;
  showPlanBadge: boolean;
  showTaskKindBadge: boolean;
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
      {showPlanBadge && message.plan && <PlanBadge plan={message.plan} />}
      {showTaskKindBadge && message.taskContract && <TaskKindBadge contract={message.taskContract} />}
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

function PlanBadge({ plan }: { plan: NonNullable<ChatMessage["plan"]> }) {
  return (
    <span className="plan-badge" title="这轮已识别任务类型">
      <Brain size={11} />
      {planIntentLabel(plan.intent)}
    </span>
  );
}

function TaskKindBadge({ contract }: { contract: NonNullable<ChatMessage["taskContract"]> }) {
  return (
    <span className="task-badge task-badge-kind" title="这轮任务的处理方向">
      <Zap size={11} />
      {taskKindLabel(contract.kind)}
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

function taskKindLabel(kind: string): string {
  const labels: Record<string, string> = {
    research: "研究",
    local_work: "本地任务",
    code_work: "代码任务",
    browser_work: "浏览器",
    analysis: "分析",
    chat: "对话",
  };
  return labels[kind] || "任务";
}

function planIntentLabel(intent: string): string {
  const labels: Record<string, string> = {
    agent_loop: "自主执行",
    direct_shell: "本地命令",
    browser_action: "浏览器动作",
    local_doc_lookup: "本地文档",
    local_file_read: "读取文件",
    local_html_artifact: "本地产物",
    local_markdown_artifact: "本地文档",
    open_recent_artifact: "打开产物",
    install_recent_artifact: "安装桌面入口",
    remove_recent_artifact: "删除产物",
    project_check: "项目检查",
    fast_research: "快速研究",
    code_engineer_task: "代码修改",
    split_small_task: "拆小修复",
    verify_previous_task: "补检查",
  };
  return labels[intent] || "任务";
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
  if (status === "completed") return "这轮已经完成，并留下了可查看的执行记录。";
  if (status === "answered") return "这轮是直接回答，没有要求外部动作。";
  return humanOutcomeReason(assessment.reason, status, failures);
}
