import { Copy, Check, ChevronDown, ChevronUp, RotateCw, Pencil, Clock, X, AlertTriangle } from "lucide-react";
import { useState, useCallback, useMemo } from "react";
import { recordFailureFeedback } from "../../api/failureFeedback";
import type { FailureFeedbackSource } from "../../api/failureFeedback";
import type { ChatMessage } from "../../stores/chatStore";
import { useChatStore } from "../../stores/chatStore";
import { InternalExecutionDetails } from "./InternalExecutionDetails";
import { AssistantMetaBadges } from "./MessageMetaBadges";
import { MarkdownText } from "./MarkdownText";
import { TaskBrief, presentationTone, type CompactTaskReply } from "./TaskBrief";
import {
  TaskDeliveryCard,
  buildDeliveryActionPrompt,
  buildTaskDelivery,
  deliveryActionRunningText,
  type TaskDelivery,
  type TaskDeliveryAction,
  type TaskDeliveryActionState,
} from "./TaskDeliveryCard";
import {
  TaskEvidencePanel,
  shouldShowEvidencePanel,
  taskAssessmentHasFailures,
} from "./TaskEvidencePanel";
import {
  TaskOutcomePanel,
  buildSplitSmallPrompt,
  buildVerifyPrompt,
  compactUserActionText,
  humanOutcomeReason,
  shouldShowTaskOutcomePanel,
  taskOutcomeTitle,
  taskOutcomeTone,
  taskStatusLabel,
} from "./TaskOutcomePanel";
import {
  TaskCodeChangeCard,
  TaskResearchCard,
  TaskWorkCard,
  buildTaskCodeChange,
  buildTaskResearch,
  buildTaskWork,
  type TaskCodeChange,
  type TaskResearch,
  type TaskWork,
} from "./TaskResultCards";
import { normalizeTaskStatus, uniqueStrings } from "./taskResultUtils";

const COLLAPSE_THRESHOLD = 500;
const PREVIEW_LENGTH = 300;

type FailureFeedbackState = {
  source: Extract<FailureFeedbackSource, "bad_answer" | "didnt_act">;
  status: "sending" | "sent" | "failed";
} | null;

function findPreviousUserText(messages: ChatMessage[], index: number): string {
  for (let i = index - 1; i >= 0; i--) {
    if (messages[i].role === "user") return messages[i].text;
  }
  return "";
}

export function MessageList({ messages }: { messages: ChatMessage[] }) {
  // The "last" assistant message gets a regenerate button — earlier
  // assistant replies are part of conversation history and re-running
  // them would invalidate the messages after.
  const lastAssistantId = useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i--) {
      if (messages[i].role === "assistant") return messages[i].id;
    }
    return null;
  }, [messages]);

  // The "last" user message gets an edit pencil — editing an earlier
  // user turn in a multi-turn chat would orphan every reply after it.
  const lastUserId = useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i--) {
      if (messages[i].role === "user") return messages[i].id;
    }
    return null;
  }, [messages]);

  // Queued messages for the active session — Hermes-style "queue"
  // mode.  Each is rendered as a dimmed placeholder row above the
  // streaming draft so the user can see (and cancel) what's waiting.
  const activeSessionId = useChatStore((s) => s.activeSessionId);
  const queued = useChatStore((s) =>
    s.queueBySession[activeSessionId || ""] || [],
  );
  const removeQueued = useChatStore((s) => s.removeQueued);

  return (
    <>
      {messages.map((message, index) => (
        <MessageBubble
          key={message.id}
          message={message}
          previousUserText={findPreviousUserText(messages, index)}
          canRegenerate={message.id === lastAssistantId}
          canEdit={message.role === "user" && message.id === lastUserId}
        />
      ))}
      {queued.map((q, idx) => (
        <QueuedRow
          key={q.id}
          queueId={q.id}
          text={q.text}
          position={idx + 1}
          total={queued.length}
          onCancel={() => removeQueued(q.id)}
        />
      ))}
    </>
  );
}

function MessageBubble({
  message,
  previousUserText,
  canRegenerate,
  canEdit,
}: {
  message: ChatMessage;
  previousUserText: string;
  canRegenerate: boolean;
  canEdit: boolean;
}) {
  const [copied, setCopied] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [rawReplyOpen, setRawReplyOpen] = useState(false);
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(message.text);
  const [deliveryActionState, setDeliveryActionState] = useState<TaskDeliveryActionState>(null);
  const [feedbackState, setFeedbackState] = useState<FailureFeedbackState>(null);
  const userActionSummary = message.role === "user" ? compactUserActionText(message.text) : null;
  const renderText = userActionSummary || message.text;
  const activeSessionId = useChatStore((s) => s.activeSessionId);
  const regenerate = useChatStore((s) => s.regenerate);
  const editUserAndResend = useChatStore((s) => s.editUserAndResend);
  const sendFollowup = useChatStore((s) => s.send);
  const sending = useChatStore((s) => s.sending);

  const plainAnswerRun = message.role === "assistant" && isPlainAnswerRun(message.taskRun);
  const inlineAnswerIntent = isInlineAnswerIntent(message.plan?.intent);
  const hasTaskRun = message.role === "assistant" && Boolean(message.taskRun) && !plainAnswerRun;
  const hasToolCalls = (message.toolCalls?.length ?? 0) > 0;
  const hasPlan = !!message.plan && message.plan.intent !== "chat";
  const hasSpecificPlan = hasPlan && message.plan?.intent !== "agent_loop";
  const hasTaskAssessment = !!message.taskAssessment && !isPlainAnswerAssessment(message) && !inlineAnswerIntent;
  const showPlanBadge = hasPlan
    && !hasTaskRun
    && !isCompactTaskReply(message.plan?.intent)
    && !isStaticReplyIntent(message.plan?.intent);
  const showMetaStats = message.role === "assistant" && !hasTaskAssessment && !hasTaskRun && message.plan?.intent !== "chat";
  const collapseAllowed = !isCompactTaskReply(message.plan?.intent);
  const isLong = collapseAllowed && renderText.length > COLLAPSE_THRESHOLD;
  const delivery = message.role === "assistant" ? buildTaskDelivery(message) : null;
  const codeChange = message.role === "assistant" && !delivery ? buildTaskCodeChange(message) : null;
  const research = message.role === "assistant" && !delivery && !codeChange ? buildTaskResearch(message) : null;
  const taskWork = message.role === "assistant" && !delivery && !codeChange && !research
    ? buildTaskWork(message)
    : null;
  const hasUserFacingGeneralTaskReply = isUserFacingGeneralTaskReply(message);
  const compactReply = message.role === "assistant" && !plainAnswerRun
    ? buildCompactTaskReply(message, { delivery, codeChange, research, taskWork })
    : null;
  const showEvidencePanel =
    message.role === "assistant"
    && !hasUserFacingGeneralTaskReply
    && !inlineAnswerIntent
    && !hasTaskRun
    && shouldShowEvidencePanel(message.taskAssessment)
    && (!delivery || taskAssessmentHasFailures(message.taskAssessment));
  const hideTextBehindDeliveryCard = message.role === "assistant" && Boolean(delivery);
  const showOutcomePanel =
    message.role === "assistant"
    && !hasUserFacingGeneralTaskReply
    && hasTaskAssessment
    && shouldShowTaskOutcomePanel(message.taskAssessment!, message.text);
  const showRawToolDetails =
    message.role === "assistant"
    && !hasUserFacingGeneralTaskReply
    && !inlineAnswerIntent
    && hasToolCalls
    && !hasTaskRun
    && (!hasTaskAssessment || showOutcomePanel);

  const previewText = useMemo(() => {
    if (!isLong || expanded) return null;
    const slice = renderText.slice(0, PREVIEW_LENGTH);
    const lastBreak = Math.max(slice.lastIndexOf("\n"), slice.lastIndexOf("。"), slice.lastIndexOf(". "));
    return lastBreak > PREVIEW_LENGTH * 0.6 ? slice.slice(0, lastBreak + 1) : slice;
  }, [expanded, isLong, renderText]);
  const showCollapseToggle = isLong && (!compactReply || rawReplyOpen);

  const copyText = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(renderText);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // ignore
    }
  }, [renderText]);

  const reportFailure = useCallback(async (source: Extract<FailureFeedbackSource, "bad_answer" | "didnt_act">) => {
    if (feedbackState?.status === "sending") return;
    setFeedbackState({ source, status: "sending" });
    try {
      await recordFailureFeedback({
        source,
        sessionId: activeSessionId,
        messageId: message.id,
        userSignal: `${source}_button`,
        userText: previousUserText,
        assistantText: message.text,
      });
      setFeedbackState({ source, status: "sent" });
    } catch {
      setFeedbackState({ source, status: "failed" });
    }
  }, [activeSessionId, feedbackState?.status, message.id, message.text, previousUserText]);

  const displayText = expanded || !isLong ? renderText : (previewText ?? renderText);

  const runDeliveryAction = useCallback(async (action: TaskDeliveryAction, item: TaskDelivery) => {
    if (sending || deliveryActionState?.status === "running") return;
    setDeliveryActionState({
      action,
      status: "running",
      message: deliveryActionRunningText(action),
    });
    try {
      await sendFollowup(buildDeliveryActionPrompt(item, action));
      setDeliveryActionState({
        action,
        status: "done",
        message: "结果已返回，最新回复已经更新。",
      });
    } catch (err) {
      setDeliveryActionState({
        action,
        status: "failed",
        message: err instanceof Error ? err.message : "动作没有发出。",
      });
    }
  }, [deliveryActionState?.status, sendFollowup, sending]);

  return (
    <article
      className={`message ${message.role}`}
      data-message-id={message.id}
    >
      {/* Meta row */}
      <div className="message-meta">
        <span>{message.role === "user" ? "你" : "冷小北"}</span>
        <time>{new Date(message.createdAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</time>
        {message.role === "assistant" && (
          <>
            <AssistantMetaBadges
              message={message}
              showPlanBadge={showPlanBadge}
              showMetaStats={showMetaStats}
              suppressTaskStatus={hasUserFacingGeneralTaskReply || inlineAnswerIntent}
            />
            <button className="copy-btn" onClick={copyText} title="复制" aria-label="复制消息">
              {copied ? <Check size={13} /> : <Copy size={13} />}
            </button>
            {canRegenerate && (
              <button
                className="copy-btn"
                onClick={() => {
                  if (sending) return;
                  void regenerate();
                }}
                disabled={sending}
                title="重试上一条消息"
                aria-label="重试上一条消息"
              >
                <RotateCw size={13} />
              </button>
            )}
            <button
              className={`copy-btn ${feedbackState?.source === "didnt_act" ? `feedback-${feedbackState.status}` : ""}`}
              onClick={() => {
                void reportFailure("didnt_act");
              }}
              disabled={feedbackState?.status === "sending"}
              title={feedbackState?.source === "didnt_act" && feedbackState.status === "sent" ? "已记录" : "标记没动手"}
              aria-label="标记没动手"
            >
              <X size={13} />
            </button>
            <button
              className={`copy-btn ${feedbackState?.source === "bad_answer" ? `feedback-${feedbackState.status}` : ""}`}
              onClick={() => {
                void reportFailure("bad_answer");
              }}
              disabled={feedbackState?.status === "sending"}
              title={feedbackState?.source === "bad_answer" && feedbackState.status === "sent" ? "已记录" : "标记答非所问"}
              aria-label="标记答非所问"
            >
              <AlertTriangle size={13} />
            </button>
          </>
        )}
        {canEdit && message.role === "user" && !editing && (
          <button
            className="copy-btn"
            onClick={() => {
              if (sending) return;
              setDraft(message.text);
              setEditing(true);
            }}
            disabled={sending}
            title="编辑并重发"
            aria-label="编辑并重发"
          >
            <Pencil size={13} />
          </button>
        )}
      </div>

      {compactReply && (
        <TaskBrief
          title={compactReply.title}
          detail={compactReply.detail}
          tone={compactReply.tone}
          rawOpen={rawReplyOpen}
          hasRaw={Boolean(message.text.trim())}
          onToggleRaw={() => setRawReplyOpen((value) => !value)}
        />
      )}

      {/* Text body */}
      {!hideTextBehindDeliveryCard && (!compactReply || rawReplyOpen || message.role === "user") && (
        <div className={`message-body ${compactReply ? "task-raw-reply" : ""}`}>
          {message.role === "assistant" ? (
            <MarkdownText text={displayText} />
          ) : editing ? (
          <textarea
            autoFocus
            value={draft}
            disabled={sending}
            onChange={(e) => setDraft(e.target.value)}
            onBlur={() => {
              const trimmed = draft.trim();
              if (!trimmed) {
                setEditing(false);
                setDraft(message.text);
                return;
              }
              if (trimmed === message.text) {
                setEditing(false);
                return;
              }
              setEditing(false);
              void editUserAndResend(message.id, trimmed);
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                const trimmed = draft.trim();
                if (!trimmed || trimmed === message.text) {
                  setEditing(false);
                  setDraft(message.text);
                  return;
                }
                setEditing(false);
                void editUserAndResend(message.id, trimmed);
              } else if (e.key === "Escape") {
                e.preventDefault();
                setDraft(message.text);
                setEditing(false);
              }
            }}
            style={{
              width: "100%",
              minHeight: 60,
              maxHeight: 240,
              padding: "6px 8px",
              fontFamily: "inherit",
              fontSize: 14,
              lineHeight: 1.5,
              background: "var(--c-bg)",
              color: "var(--c-text)",
              border: "1px solid var(--c-accent)",
              borderRadius: 4,
              resize: "vertical",
            }}
          />
          ) : (
            <p>{displayText}</p>
          )}
        </div>
      )}

      {delivery && (
        <TaskDeliveryCard
          delivery={delivery}
          disabled={sending || deliveryActionState?.status === "running"}
          actionState={deliveryActionState}
          onAction={(action) => {
            void runDeliveryAction(action, delivery);
          }}
        />
      )}
      {codeChange && <TaskCodeChangeCard change={codeChange} />}
      {research && <TaskResearchCard research={research} />}
      {taskWork && !hasUserFacingGeneralTaskReply && <TaskWorkCard work={taskWork} />}

      {showOutcomePanel && (
        <TaskOutcomePanel
          assessment={message.taskAssessment!}
          messageText={message.text}
          contract={message.taskContract}
          canRetry={canRegenerate}
          retryDisabled={sending}
          onRetry={() => {
            if (sending) return;
            void regenerate();
          }}
          onSplitSmall={() => {
            if (sending) return;
            void sendFollowup(buildSplitSmallPrompt(message));
          }}
          onVerify={() => {
            if (sending) return;
            void sendFollowup(buildVerifyPrompt(message));
          }}
        />
      )}

      {showEvidencePanel && (
        <TaskEvidencePanel assessment={message.taskAssessment!} intent={message.plan?.intent} />
      )}

      {showRawToolDetails && <InternalExecutionDetails toolCalls={message.toolCalls!} />}

      {/* Expand/collapse */}
      {showCollapseToggle && (
        <button
          className="collapse-toggle"
          onClick={() => setExpanded((v) => !v)}
          aria-label={expanded ? "收起" : "展开"}
        >
          {expanded ? (
            <><ChevronUp size={14} /> 收起</>
          ) : (
            <><ChevronDown size={14} /> 展开全部 ({Math.round(message.text.length / 1024)}KB)</>
          )}
        </button>
      )}

    </article>
  );
}

function buildCompactTaskReply(
  message: ChatMessage,
  cards: {
    delivery: TaskDelivery | null;
    codeChange: TaskCodeChange | null;
    research: TaskResearch | null;
    taskWork: TaskWork | null;
  },
): CompactTaskReply | null {
  if (cards.delivery) {
    return null;
  }
  if (isPlainAnswerRun(message.taskRun) || message.plan?.intent === "fast_research") {
    return null;
  }
  if (cards.taskWork) {
    return null;
  }
  if (message.taskRun?.presentation) {
    return {
      title: message.taskRun.presentation.headline,
      detail: message.taskRun.presentation.detail,
      tone: presentationTone(message.taskRun.presentation.tone),
    };
  }
  if (cards.codeChange) {
    return {
      title: cards.codeChange.headline,
      detail: cards.codeChange.detail,
      tone: cards.codeChange.tone,
    };
  }
  if (cards.research?.tone === "browser") {
    return {
      title: cards.research.headline,
      detail: cards.research.detail,
      tone: cards.research.verified ? "ok" : "warn",
    };
  }
  if (message.taskAssessment && shouldShowTaskOutcomePanel(message.taskAssessment, message.text)) {
    const status = normalizeTaskStatus(message.taskAssessment.status || "unknown", message.text);
    const failures = uniqueStrings(message.taskAssessment.evidence?.failures ?? []);
    return {
      title: taskOutcomeTitle(status),
      detail: humanOutcomeReason(message.taskAssessment.reason, status, failures),
      tone: taskOutcomeTone(status),
    };
  }
  return null;
}

function isPlainAnswerRun(run?: ChatMessage["taskRun"]): boolean {
  return Boolean(run && (run.status === "answered" || run.kind === "chat"));
}

function isPlainAnswerAssessment(message: ChatMessage): boolean {
  if (!message.taskAssessment) return false;
  const status = normalizeTaskStatus(message.taskAssessment.status || "unknown", message.text);
  return status === "answered";
}

function isUserFacingGeneralTaskReply(message: ChatMessage): boolean {
  if (message.role !== "assistant" || message.plan?.intent !== "general_task") return false;
  const status = normalizeTaskStatus(message.taskAssessment?.status || "unknown", message.text);
  if (["blocked", "failed", "incomplete", "stalled"].includes(status)) return false;
  const text = message.text.trim();
  if (!text) return false;
  const compact = text.replace(/\s+/g, "");
  if (compact.startsWith("这轮只留下了处理记录")) return false;
  if (compact.startsWith("这轮已经动手，但还没形成可用结论")) return false;
  if (compact.startsWith("已执行，待检查") && !/[`/][^`，。；\s]+/.test(text)) return false;
  return true;
}

function isStaticReplyIntent(intent?: string): boolean {
  return intent === "gateway_restart";
}

function isInlineAnswerIntent(intent?: string): boolean {
  return intent === "fast_research";
}

function isCompactTaskReply(intent?: string): boolean {
  return intent === "fast_research"
    || intent === "project_check"
    || intent === "local_html_artifact"
    || intent === "local_markdown_artifact"
    || intent === "code_engineer_task"
    || intent === "split_small_task"
    || intent === "verify_previous_task"
    || intent === "open_recent_artifact"
    || intent === "install_recent_artifact"
    || intent === "remove_recent_artifact";
}

// ── Queued message row ────────────────────────────────────────────
// A dimmed placeholder showing a message the user sent while another
// stream is in flight (Hermes-style "queue" mode).  Shows position
// in queue + a small × to cancel.  When the stream completes, the
// queue drains and the head pops — a normal user message + draft
// pair replaces this row via the regular send() flow.

function QueuedRow({
  queueId,
  text,
  position,
  total,
  onCancel,
}: {
  queueId: string;
  text: string;
  position: number;
  total: number;
  onCancel: () => void;
}) {
  return (
    <article
      className="message user queued"
      data-queue-id={queueId}
      style={{ opacity: 0.55 }}
    >
      <div className="message-meta">
        <span>你</span>
        <time>
          <Clock size={11} style={{ verticalAlign: -1, marginRight: 4 }} />
          排队中 {position}/{total}
        </time>
        <button
          type="button"
          className="copy-btn"
          onClick={onCancel}
          title="从队列移除"
          aria-label="从队列移除"
          style={{ marginLeft: "auto" }}
        >
          <X size={13} />
        </button>
      </div>
      <div className="message-body">
        <p>{text}</p>
      </div>
    </article>
  );
}
