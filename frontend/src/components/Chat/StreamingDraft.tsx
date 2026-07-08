import { Bot, BrainCircuit, StopCircle } from "lucide-react";
import type { ChatMessage } from "../../stores/chatStore";
import { shortPath } from "./evidenceLabels";

export function StreamingDraft({
  message,
  elapsed,
  onCancel,
}: {
  message: ChatMessage;
  elapsed: number;
  onCancel: () => void;
}) {
  const streaming = message.streaming;
  const completedSteps = streaming?.completedSteps || 0;
  const hasCompletedSteps = completedSteps > 0;
  const taskProgress = streaming?.progress;
  const hasText = !!message.text;
  const showProgressStrip = Boolean(taskProgress) || hasCompletedSteps;
  const phaseLabel = (() => {
    if (taskProgress?.label) return taskProgress.label;
    if (hasCompletedSteps) return "正在继续处理";
    if (elapsed < 3) return "正在处理";
    if (elapsed < 12) return "还在处理";
    return "内容比较多，可能要久一点";
  })();

  return (
    <article className="message assistant pending">
      <div className="message-meta">
        <span>冷小北</span>
        <time>处理中 · {elapsed}s</time>
        <button
          type="button"
          className="stream-stop-btn"
          onClick={onCancel}
          title="停止当前回复"
          aria-label="停止当前回复"
        >
          <StopCircle size={13} />
          <span>停止</span>
        </button>
      </div>
      {showProgressStrip && (
        <TaskProgressStrip
          progress={taskProgress}
          completedSteps={completedSteps}
        />
      )}
      {!showProgressStrip && (
        <p style={{ display: "flex", alignItems: "center", gap: 8, margin: "6px 0 0" }}>
          <Bot size={16} />
          <span>
            {phaseLabel}
            {!hasText && !hasCompletedSteps && (
              <span style={{ opacity: 0.6 }}> · 正在等待第一步结果</span>
            )}
          </span>
        </p>
      )}
      {hasText && (
        <div className="message-body">
          <pre className="stream-running-text">{message.text}</pre>
        </div>
      )}
    </article>
  );
}

function TaskProgressStrip({
  progress,
  completedSteps,
}: {
  progress?: NonNullable<ChatMessage["streaming"]>["progress"];
  completedSteps: number;
}) {
  const mainLabel = progress?.label || (completedSteps > 0 ? "正在继续处理" : "正在准备执行");
  const sideLabel = streamProgressDetail(progress?.detail || "");
  return (
    <div className="task-progress-strip" title="正在处理">
      <div className="task-progress-main">
        <BrainCircuit size={13} />
        <strong>当前动作</strong>
        <span>{mainLabel}</span>
      </div>
      <div className="task-progress-side">
        {completedSteps > 0 && <span>已完成 {completedSteps} 步</span>}
        {sideLabel && <span>{sideLabel}</span>}
      </div>
    </div>
  );
}

function streamProgressDetail(value: string): string {
  const raw = String(value || "").trim();
  if (!raw) return "";
  if (/^(?:\/Users|\/tmp|~\/)/.test(raw)) return `目标 · ${shortPath(raw)}`;
  if (/^https?:\/\//i.test(raw)) {
    try {
      const url = new URL(raw);
      return `目标 · ${url.hostname}`;
    } catch {
      return "目标 · 网页";
    }
  }
  const compact = raw.replace(/\s+/g, " ");
  return `目标 · ${compact.length > 46 ? `${compact.slice(0, 45)}...` : compact}`;
}
