import { AlertTriangle, Check, Copy, ListChecks, RefreshCw, ShieldCheck, X } from "lucide-react";
import { useCallback, useState } from "react";
import type { ChatMessage } from "../../stores/chatStore";
import { shortPath } from "./evidenceLabels";
import { normalizeTaskStatus, uniqueStrings } from "./taskResultUtils";

export function TaskOutcomePanel({
  assessment,
  messageText,
  contract,
  taskRun,
  canRetry,
  retryDisabled,
  onRetry,
  onSplitSmall,
  onVerify,
}: {
  assessment?: NonNullable<ChatMessage["taskAssessment"]>;
  messageText: string;
  contract?: ChatMessage["taskContract"];
  taskRun?: ChatMessage["taskRun"];
  canRetry: boolean;
  retryDisabled: boolean;
  onRetry: () => void;
  onSplitSmall: () => void;
  onVerify: () => void;
}) {
  const [copied, setCopied] = useState(false);
  const status = normalizeTaskStatus(taskRun?.status || assessment?.status || "unknown", taskRun?.user_result || messageText);
  const failures = uniqueStrings([
    ...(assessment?.evidence?.failures ?? []),
    ...(taskRun?.failure?.evidence ?? []),
  ]);
  const title = taskRun?.presentation?.headline || taskOutcomeTitle(status);
  const reason = taskRun?.presentation?.detail
    || taskRun?.failure?.summary
    || humanOutcomeReason(assessment?.reason || "", status, failures);
  const next = taskRun?.failure?.next_step || taskOutcomeNextAction(status, contract, failures);
  const primaryActionId = taskRun?.presentation?.primary_action?.id || "";
  const verifyFirst = primaryActionId === "verify" || (!primaryActionId && shouldShowVerifyAction(status));
  const splitFirst = !primaryActionId && shouldShowSplitSmallAction(status) && !verifyFirst;
  const copyReason = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(`${title}\n还差：${reason}\n建议：${next}`);
      setCopied(true);
      setTimeout(() => setCopied(false), 1200);
    } catch {
      // ignore
    }
  }, [next, reason, title]);

  return (
    <div className={`task-outcome-panel task-outcome-${taskOutcomeTone(status)}`}>
      <div className="task-outcome-main">
        <div className="task-outcome-title">
          {taskOutcomeIcon(status)}
          <strong>{title}</strong>
        </div>
        <div className="task-outcome-lines">
          <p><span>还差</span>{reason}</p>
          <p><span>建议</span>{next}</p>
        </div>
      </div>
      <div className="task-outcome-actions">
        {verifyFirst && (
          <button
            className="trace-link task-outcome-primary-action"
            onClick={onVerify}
            disabled={retryDisabled}
            title="基于上一轮记录补一次真实检查"
          >
            <ShieldCheck size={12} />
            补检查
          </button>
        )}
        {splitFirst && (
          <button
            className="trace-link task-outcome-primary-action"
            onClick={onSplitSmall}
            disabled={retryDisabled}
            title="把原目标缩成一个更小、更容易验证的下一步"
          >
            <ListChecks size={12} />
            拆小再试
          </button>
        )}
        {canRetry && (
          <button
            className="trace-link"
            onClick={onRetry}
            disabled={retryDisabled}
            title="重新发送上一条用户消息"
          >
            <RefreshCw size={12} />
            重试这一轮
          </button>
        )}
        {shouldShowSplitSmallAction(status) && !splitFirst && (
          <button
            className="trace-link"
            onClick={onSplitSmall}
            disabled={retryDisabled}
            title="把原目标缩成一个更小、更容易验证的下一步"
          >
            <ListChecks size={12} />
            拆小再试
          </button>
        )}
        <button
          className="trace-link"
          onClick={() => void copyReason()}
          title="复制这次没完成的原因"
        >
          {copied ? <Check size={12} /> : <Copy size={12} />}
          复制原因
        </button>
      </div>
    </div>
  );
}

export function buildVerifyPrompt(message: ChatMessage): string {
  const run = message.taskRun;
  const contract = message.taskContract;
  const assessment = message.taskAssessment;
  const evidence = run?.evidence || assessment?.evidence;
  const status = normalizeTaskStatus(run?.status || assessment?.status || "unknown", run?.user_result || message.text);
  const objective = run?.objective?.trim() || contract?.objective?.trim() || "上一次处理";
  const changed = uniqueStrings([
    ...(evidence?.files_changed ?? []),
    ...(evidence?.artifacts ?? []),
    ...taskRunArtifactPaths(run),
  ]).slice(0, 6);
  const commands = uniqueStrings(evidence?.commands_run ?? []).slice(0, 4);
  const failures = uniqueStrings([
    ...(evidence?.failures ?? []),
    ...(run?.failure?.evidence ?? []),
    ...(run?.failure?.summary ? [run.failure.summary] : []),
  ]).slice(0, 3);
  const statusLabel = run?.presentation?.status_label || taskStatusLabel(status, assessment);

  const lines = [
    "补一次检查，确认上一次处理真的可用。",
    "",
    `原目标：${objective}`,
    `上一轮状态：${statusLabel}`,
  ];
  if (changed.length) {
    lines.push(`相关文件/产物：${changed.join("；")}`);
  }
  if (commands.length) {
    lines.push(`已有命令：${commands.join("；")}`);
  }
  if (failures.length) {
    lines.push(`已知问题：${failures.join("；")}`);
  }
  lines.push("");
  lines.push("要求：");
  lines.push("- 必须实际运行检查命令或文件存在性检查。");
  lines.push("- 只汇报检查结果，不要写长报告。");
  lines.push("- 如果无法检查，直接说缺少什么。");
  return lines.join("\n");
}

export function compactUserActionText(text: string): string | null {
  const raw = (text || "").trim();
  if (!raw.includes("要求：")) return null;
  const firstLine = raw.split(/\n+/).find((line) => line.trim())?.trim() || "";
  const title = extractPromptLabel(raw, "标题")
    || extractPromptLabel(raw, "原目标")
    || "上一次处理";
  const path = extractPromptLabel(raw, "产物路径")
    || extractPromptLabel(raw, "桌面入口")
    || extractPromptLabel(raw, "相关文件/产物")
    || extractPromptLabel(raw, "已有改动/相关文件");

  if (firstLine.includes("打开这个桌面入口")) {
    return `打开桌面入口：${title}`;
  }
  if (firstLine.includes("打开这个本地产物")) {
    return `打开本地产物：${title}`;
  }
  if (firstLine.includes("装到桌面")) {
    return `装到桌面：${title}`;
  }
  if (firstLine.includes("删除这个本地产物")) {
    return `删除本地产物：${title}`;
  }
  if (firstLine.includes("补一次检查")) {
    return path ? `补检查：${shortActionTarget(path)}` : `补检查：${title}`;
  }
  if (firstLine.includes("最小可验证动作")) {
    return `拆小再试：${title}`;
  }
  return null;
}

export function buildSplitSmallPrompt(message: ChatMessage): string {
  const run = message.taskRun;
  const contract = message.taskContract;
  const assessment = message.taskAssessment;
  const evidence = run?.evidence || assessment?.evidence;
  const status = normalizeTaskStatus(run?.status || assessment?.status || "unknown", run?.user_result || message.text);
  const objective = run?.objective?.trim() || contract?.objective?.trim() || "上一次处理";
  const checks = uniqueStrings([
    ...(run?.plan ?? []),
    ...(contract?.acceptance_checks ?? []),
  ]).slice(0, 4);
  const failures = uniqueStrings([
    ...(evidence?.failures ?? []),
    ...(run?.failure?.evidence ?? []),
    ...(run?.failure?.summary ? [run.failure.summary] : []),
  ]).slice(0, 3);
  const changed = uniqueStrings([
    ...(evidence?.files_changed ?? []),
    ...taskRunArtifactPaths(run),
  ]).slice(0, 5);
  const verification = uniqueStrings([
    ...(evidence?.verification ?? []),
    ...(run?.verification?.checks ?? []),
  ]).slice(0, 3);
  const statusLabel = run?.presentation?.status_label || taskStatusLabel(status, assessment);

  const lines = [
    "把上一次处理拆成一个最小可验证动作，然后只执行第一步。",
    "",
    `原目标：${objective}`,
    `上一轮状态：${statusLabel}`,
  ];
  if (failures.length) {
    lines.push(`失败点：${failures.join("；")}`);
  }
  if (changed.length) {
    lines.push(`已有改动/相关文件：${changed.join("；")}`);
  }
  if (verification.length) {
    lines.push(`已有检查：${verification.join("；")}`);
  }
  if (checks.length) {
    lines.push("原验收条件：");
    lines.push(...checks.map((item) => `- ${item}`));
  }
  lines.push("");
  lines.push("要求：");
  lines.push("- 不要写长报告。");
  lines.push("- 只选一个最小动作执行。");
  lines.push("- 必须实际执行，并在结果里简短说明查了什么、改了什么或跑了什么。");
  lines.push("- 如果还是不能执行，直接说阻塞点。");
  return lines.join("\n");
}

function taskRunArtifactPaths(run?: ChatMessage["taskRun"]): string[] {
  return uniqueStrings((run?.artifacts ?? []).map((item) => item.path));
}

export function taskStatusLabel(
  status: string,
  assessment?: NonNullable<ChatMessage["taskAssessment"]>,
): string {
  const evidence = assessment?.evidence;
  if (status === "completed") {
    if (evidence?.artifacts?.length) return "已生成产物";
    if (evidence?.browser_actions?.length) return "浏览器已操作";
    if (evidence?.web_queries?.length) return "已整理资料";
    if (evidence?.files_read?.length) return "已读文件";
    if (evidence?.files_changed?.length) return "已处理文件";
    if (evidence?.commands_run?.length) return "命令已执行";
    return "已完成";
  }
  const labels: Record<string, string> = {
    answered: "已回答",
    completed_unverified: "做了，待检查",
    incomplete: "没做完整",
    blocked: "卡住了",
    stalled: "没有执行",
  };
  return labels[status] || status;
}

export function shouldShowTaskOutcomePanel(
  assessment: NonNullable<ChatMessage["taskAssessment"]>,
  messageText: string,
): boolean {
  const status = normalizeTaskStatus(assessment.status || "unknown", messageText);
  return status === "blocked"
    || status === "stalled"
    || status === "incomplete"
    || status === "completed_unverified";
}

export function shouldShowTaskRunOutcomePanel(taskRun?: ChatMessage["taskRun"]): boolean {
  if (!taskRun || taskRun.kind === "chat" || taskRun.status === "answered") return false;
  const status = normalizeTaskStatus(taskRun.status || "unknown", taskRun.user_result || "");
  return Boolean(taskRun.failure)
    || status === "blocked"
    || status === "failed"
    || status === "completed_unverified"
    || status === "cancelled";
}

export function taskOutcomeTitle(status: string): string {
  const labels: Record<string, string> = {
    blocked: "卡住了",
    stalled: "没有执行",
    incomplete: "事情没做完整",
    completed_unverified: "做了，但还没验证",
  };
  return labels[status] || "需要你确认";
}

export function taskOutcomeTone(status: string): "warn" | "error" {
  if (status === "completed_unverified") return "warn";
  if (status === "incomplete") return "warn";
  return "error";
}

export function humanOutcomeReason(reason: string, status: string, failures: string[]): string {
  const raw = (reason || "").trim();
  if (raw === "task required tools but no tool was executed") {
    return "这类事需要它实际动手，但刚才没有开始执行。";
  }
  if (raw === "final reply indicates the loop stalled or hit repeated tool calls") {
    return "它在同一步附近打转，最后只给了一个不可靠的总结。";
  }
  if (raw === "all observed tool activity failed or produced no usable progress") {
    return "已经尝试过，但没有产出可用结果。";
  }
  if (raw === "artifact was expected but no created/changed file was observed") {
    return "这次应该交付文件，但没有看到实际产物。";
  }
  if (raw === "work progressed but no verification command/result was observed") {
    return "已经做了一部分，但还没有检查它是否真的可用。";
  }
  if (raw === "browser action was expected but not observed") {
    return "这次应该打开或操作浏览器，但没有看到真实动作。";
  }
  if (failures.length) {
    return `失败点：${humanFailureDetail(failures[0])}`;
  }
  if (raw) return "刚才没有完成，具体原因已记录。";
  if (status === "completed_unverified") return "已经有进展，但还没确认结果可用。";
  return "现在还不能确认这件事已经办完。";
}

function humanFailureDetail(value: string): string {
  const text = String(value || "").trim();
  const lower = text.toLowerCase();
  if (!text) return "没有拿到可用结果。";
  if (lower.includes("timeout") || lower.includes("timed out")) return "等待时间太长，结果没有返回。";
  if (lower.includes("connection") || lower.includes("network") || lower.includes("fetch")) return "连接本地服务时中断。";
  if (lower.includes("permission") || lower.includes("forbidden") || lower.includes("unauthorized")) return "权限不足，动作没有执行成功。";
  if (lower.includes("not found") || lower.includes("404")) return "目标内容没有找到。";
  if (lower.includes("api") || lower.includes("json") || lower.includes("traceback") || lower.includes("tool")) {
    return "执行时遇到内部错误，细节已记录。";
  }
  if (/^\/Users\//.test(text) || text.includes("\\n") || text.length > 90) {
    return "这一步没有产出可用结果，细节已记录。";
  }
  return text;
}

function shouldShowSplitSmallAction(status: string): boolean {
  return status === "blocked"
    || status === "stalled"
    || status === "incomplete"
    || status === "completed_unverified";
}

function shouldShowVerifyAction(status: string): boolean {
  return status === "completed_unverified";
}

function taskOutcomeIcon(status: string) {
  if (status === "completed_unverified") return <ShieldCheck size={14} />;
  if (status === "incomplete") return <AlertTriangle size={14} />;
  if (status === "stalled") return <X size={14} />;
  return <AlertTriangle size={14} />;
}

function taskOutcomeNextAction(
  status: string,
  contract?: ChatMessage["taskContract"],
  failures: string[] = [],
): string {
  if (status === "completed_unverified") {
    return "先补一次检查，确认文件、页面或命令真的可用。";
  }
  if (status === "incomplete" && contract?.artifact_expected) {
    return "把目标缩成一个明确产物，再让它只做这一小步。";
  }
  if (status === "stalled") {
    return "优先拆小再试，避免它继续原地空转。";
  }
  if (failures.length) {
    return "按失败点缩小范围，再重试或拆成更小一步。";
  }
  return "重试前先把目标拆成一个更小、更明确的动作。";
}

function extractPromptLabel(text: string, label: string): string {
  const pattern = new RegExp(`^\\s*${escapeRegExp(label)}\\s*[:：]\\s*(.+?)\\s*$`, "m");
  const match = pattern.exec(text || "");
  return match?.[1]?.trim() || "";
}

function shortActionTarget(value: string): string {
  const first = value.split(/[；;\n]/).find((item) => item.trim())?.trim() || value;
  if (first.startsWith("/") || first.startsWith("~/")) return shortPath(first);
  return first.length > 42 ? `${first.slice(0, 41)}...` : first;
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}
