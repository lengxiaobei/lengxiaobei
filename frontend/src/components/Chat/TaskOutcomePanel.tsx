import { AlertTriangle, Check, Copy, ListChecks, RefreshCw, ShieldCheck, X } from "lucide-react";
import { useCallback, useState } from "react";
import type { ChatMessage } from "../../stores/chatStore";
import { shortPath } from "./evidenceLabels";
import { normalizeTaskStatus, uniqueStrings } from "./taskResultUtils";

export function TaskOutcomePanel({
  taskRun,
  canRetry,
  retryDisabled,
  onRetry,
  onSplitSmall,
  onVerify,
}: {
  taskRun: NonNullable<ChatMessage["taskRun"]>;
  canRetry: boolean;
  retryDisabled: boolean;
  onRetry: () => void;
  onSplitSmall: () => void;
  onVerify: () => void;
}) {
  const [copied, setCopied] = useState(false);
  const status = normalizeTaskStatus(taskRun.status || "unknown");
  const title = taskRun.presentation?.headline || taskOutcomeTitle(status);
  const reason = taskRun.presentation?.detail || taskOutcomeReasonFallback(status);
  const next = taskRun.presentation?.next_step
    || taskRun.presentation?.primary_action?.label
    || taskOutcomeNextAction(status);
  const primaryActionId = taskRun.presentation?.primary_action?.id || "";
  const verifyFirst = primaryActionId === "verify";
  const splitFirst = primaryActionId === "split_small";
  const hasVerifyAction = hasTaskOutcomeAction(taskRun, "verify");
  const hasSplitSmallAction = hasTaskOutcomeAction(taskRun, "split_small");
  const tone = taskRun.presentation?.tone === "error" ? "error" : taskOutcomeTone(status);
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
    <div className={`task-outcome-panel task-outcome-${tone}`}>
      <div className="task-outcome-main">
        <div className="task-outcome-title">
          {taskOutcomeIcon(tone, status)}
          <strong>{title}</strong>
        </div>
        <div className="task-outcome-lines">
          <p><span>还差</span>{reason}</p>
          <p><span>建议</span>{next}</p>
        </div>
      </div>
      <div className="task-outcome-actions">
        {verifyFirst && hasVerifyAction && (
          <button
            className="task-action-link task-outcome-primary-action"
            onClick={onVerify}
            disabled={retryDisabled}
            title="基于上一轮记录补一次真实检查"
          >
            <ShieldCheck size={12} />
            补检查
          </button>
        )}
        {splitFirst && hasSplitSmallAction && (
          <button
            className="task-action-link task-outcome-primary-action"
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
            className="task-action-link"
            onClick={onRetry}
            disabled={retryDisabled}
            title="重新发送上一条用户消息"
          >
            <RefreshCw size={12} />
            重试这一轮
          </button>
        )}
        {hasSplitSmallAction && !splitFirst && (
          <button
            className="task-action-link"
            onClick={onSplitSmall}
            disabled={retryDisabled}
            title="把原目标缩成一个更小、更容易验证的下一步"
          >
            <ListChecks size={12} />
            拆小再试
          </button>
        )}
        <button
          className="task-action-link"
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

export function taskOutcomeActionPayloadText(message: ChatMessage, actionId: string): string {
  const run = message.taskRun;
  const action = findTaskOutcomeAction(run, actionId);
  return action?.prompt || action?.label || taskOutcomeActionFallbackLabel(actionId);
}

export function buildVerifyDisplayText(message: ChatMessage): string {
  const run = message.taskRun;
  if (!run) return "补检查：上一次处理";
  const evidence = run.evidence || {};
  const changed = uniqueStrings([
    ...(evidence?.files_changed ?? []),
    ...(evidence?.artifacts ?? []),
    ...taskRunArtifactPaths(run),
  ]);
  const target = changed[0] || run.objective || "上一次处理";
  return `补检查：${shortActionTarget(target)}`;
}

export function buildSplitSmallDisplayText(message: ChatMessage): string {
  const run = message.taskRun;
  const target = run?.objective || "上一次处理";
  return `拆小再试：${shortActionTarget(target)}`;
}

function taskRunArtifactPaths(run?: ChatMessage["taskRun"]): string[] {
  return uniqueStrings((run?.artifacts ?? []).map((item) => item.path));
}

function hasTaskOutcomeAction(run: NonNullable<ChatMessage["taskRun"]>, actionId: string): boolean {
  return Boolean(findTaskOutcomeAction(run, actionId));
}

function findTaskOutcomeAction(run: ChatMessage["taskRun"] | undefined, actionId: string): Record<string, string> | null {
  if (!run) return null;
  const primary = run.presentation?.primary_action || null;
  if (primary?.id === actionId) return primary;
  return (run.next_actions || []).find((action) => action.id === actionId) || null;
}

function taskOutcomeActionFallbackLabel(actionId: string): string {
  if (actionId === "verify") return "补检查";
  if (actionId === "split_small") return "拆小再试";
  return "继续处理";
}

export function taskStatusLabel(
  status: string,
  run?: ChatMessage["taskRun"],
): string {
  const evidence = run?.evidence;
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

export function shouldShowTaskRunOutcomePanel(taskRun?: ChatMessage["taskRun"]): boolean {
  if (!taskRun || taskRun.kind === "chat" || taskRun.status === "answered") return false;
  const status = normalizeTaskStatus(taskRun.status || "unknown");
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

export function taskOutcomeReasonFallback(status: string): string {
  if (status === "completed_unverified") {
    return "已经有进展，但还没确认结果可用。";
  }
  if (status === "incomplete") {
    return "只完成了一部分，还缺关键步骤或检查。";
  }
  if (status === "blocked") {
    return "当前条件不足，动作没有继续执行。";
  }
  if (status === "stalled") {
    return "这轮没有形成新的有效动作。";
  }
  return "现在还不能确认这件事已经办完。";
}

function taskOutcomeIcon(tone: "warn" | "error", status: string) {
  if (tone === "error") return <X size={14} />;
  if (status === "completed_unverified") return <ShieldCheck size={14} />;
  if (status === "incomplete") return <AlertTriangle size={14} />;
  return <AlertTriangle size={14} />;
}

function taskOutcomeNextAction(status: string): string {
  if (status === "completed_unverified") {
    return "先补一次检查，确认文件、页面或命令真的可用。";
  }
  if (status === "stalled") {
    return "优先拆小再试，避免它继续原地空转。";
  }
  return "重试前先把目标拆成一个更小、更明确的动作。";
}

function shortActionTarget(value: string): string {
  const first = value.split(/[；;\n]/).find((item) => item.trim())?.trim() || value;
  if (first.startsWith("/") || first.startsWith("~/")) return shortPath(first);
  return first.length > 42 ? `${first.slice(0, 41)}...` : first;
}
