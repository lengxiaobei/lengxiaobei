import { Bot, BrainCircuit, CheckCircle2, ChevronDown, ChevronUp, MessageSquare, Pencil, PlugZap, Plus, Quote, RotateCcw, Search, StopCircle, Terminal, Trash2, Wrench, XCircle, BookOpen, ArrowDown } from "lucide-react";
import type { ReactNode } from "react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { shortPath, toolLabel } from "../components/Chat/evidenceLabels";
import { InputArea } from "../components/Chat/InputArea";
import { MessageList } from "../components/Chat/MessageList";
import { useChatStore } from "../stores/chatStore";
import { useSystemStore } from "../stores/systemStore";
import type { ChatMessage, StreamingTool } from "../stores/chatStore";

export function ChatPage() {
  const {
    messages, sending, send, clear, cancel,
    sessions, activeSessionId, sessionsLoading,
    loadSessions, switchSession, createNewSession, deleteSession, renameSession,
    busyInputMode, setBusyInputMode,
  } = useChatStore();
  const { status, wsConnected, apiBase, refreshStatus } = useSystemStore();
  const logRef = useRef<HTMLDivElement>(null);
  const hasMessages = messages.length > 0;
  const [pickerOpen, setPickerOpen] = useState(false);
  const [llmStatus, setLlmStatus] = useState<LlmStatus | null>(null);
  const [modelSwitching, setModelSwitching] = useState(false);
  const modelRecoveryProbeAtRef = useRef(0);
  // True when the chat log is scrolled away from the bottom (user is
  // reading an old turn).  The "↓" button shows; click jumps back.
  const [scrolledAway, setScrolledAway] = useState(false);

  // Pull session list once on mount; loadSessions also fires after every
  // send so the badge ticks up without manual refresh.
  useEffect(() => {
    loadSessions().catch(() => undefined);
  }, [loadSessions]);

  const refreshLlmStatus = useCallback(async () => {
    const res = await fetch(`${apiBase}/api/llm/status`);
    if (res.ok) setLlmStatus(await res.json());
  }, [apiBase]);

  useEffect(() => {
    const probeKey = "lengxiaobei-model-health-probe-at";
    const lastProbeAt = Number(window.sessionStorage.getItem(probeKey) || "0");
    const probe = async () => {
      try {
        if (Date.now() - lastProbeAt < 60_000) {
          await refreshLlmStatus();
          await refreshStatus();
          return;
        }
        window.sessionStorage.setItem(probeKey, String(Date.now()));
        await fetch(`${apiBase}/api/llm/health-check`, { method: "POST" });
        await refreshLlmStatus();
        await refreshStatus();
      } catch {
        await refreshLlmStatus().catch(() => undefined);
        await refreshStatus().catch(() => undefined);
      }
    };
    probe();
  }, [apiBase, refreshLlmStatus, refreshStatus]);

  useEffect(() => {
    if (!status?.model || status.model.usable) return;
    if (Date.now() - modelRecoveryProbeAtRef.current < 5_000) return;
    modelRecoveryProbeAtRef.current = Date.now();
    const recover = async () => {
      try {
        await fetch(`${apiBase}/api/llm/health-check`, { method: "POST" });
      } finally {
        await refreshLlmStatus().catch(() => undefined);
        await refreshStatus().catch(() => undefined);
      }
    };
    recover();
  }, [apiBase, refreshLlmStatus, refreshStatus, status?.model?.usable]);

  // Live elapsed counter while sending — without this, a 25 s tool-using
  // reply looks indistinguishable from a stuck request.
  const [elapsed, setElapsed] = useState(0);
  useEffect(() => {
    if (!sending) {
      setElapsed(0);
      return;
    }
    const start = Date.now();
    setElapsed(0);
    const id = window.setInterval(() => setElapsed(Math.floor((Date.now() - start) / 1000)), 250);
    return () => window.clearInterval(id);
  }, [sending]);

  // The streaming draft is the last assistant message whose `streaming`
  // field is set.  MessageList renders normal messages; the draft gets
  // its own block below so progressive events can flow into it.
  const draft = useMemo<ChatMessage | null>(() => {
    for (let i = messages.length - 1; i >= 0; i--) {
      const m = messages[i];
      if (m.role === "assistant" && m.streaming) return m;
    }
    return null;
  }, [messages]);
  // Filter the draft out of the list passed to MessageList so we don't
  // double-render an empty bubble for it.
  const listMessages = useMemo(
    () => (draft ? messages.filter((m) => m.id !== draft.id) : messages),
    [messages, draft],
  );

  useEffect(() => {
    logRef.current?.scrollTo({ top: logRef.current.scrollHeight, behavior: "smooth" });
    // New content arrived → reset the "scrolled away" flag.
    setScrolledAway(false);
  }, [messages, sending, draft?.streaming?.tools?.length, draft?.text]);

  // Track scroll position so we know whether to show the "↓" button.
  useEffect(() => {
    const el = logRef.current;
    if (!el) return;
    const onScroll = () => {
      // Within ~80 px of the bottom counts as "at the bottom".
      const distance = el.scrollHeight - el.scrollTop - el.clientHeight;
      setScrolledAway(distance > 80);
    };
    el.addEventListener("scroll", onScroll, { passive: true });
    return () => el.removeEventListener("scroll", onScroll);
  }, []);

  const scrollToBottom = () => {
    logRef.current?.scrollTo({ top: logRef.current.scrollHeight, behavior: "smooth" });
  };

  // Selected-text quote reply (Hermes pattern).  When the user
  // selects any non-empty text inside the messages area, a floating
  // "引用所选" button appears above the selection.  Click → the
  // selected text is formatted as a `> ` markdown quote and
  // appended to the composer with blank lines around it.  The LLM
  // then sees the quote inline (standard markdown) — no client_id
  // round-trip, no schema field, no id-tracking.  100% frontend.
  const [quoteButton, setQuoteButton] = useState<{
    text: string;
    x: number;
    y: number;
  } | null>(null);
  useEffect(() => {
    const isInsideChatLog = (node: Node | null): boolean => {
      if (!node) return false;
      const log = logRef.current;
      if (!log) return false;
      const el = node.nodeType === Node.ELEMENT_NODE ? (node as Element) : node.parentElement;
      return !!(el && log.contains(el));
    };
    const getSelectionInfo = () => {
      const sel = window.getSelection();
      if (!sel || sel.isCollapsed || sel.rangeCount === 0) return null;
      const range = sel.getRangeAt(0);
      if (!isInsideChatLog(range.startContainer) || !isInsideChatLog(range.endContainer)) return null;
      const text = sel.toString().replace(/ /g, " ").trim();
      if (!text) return null;
      const rect = range.getBoundingClientRect();
      if (!rect || (!rect.width && !rect.height)) return null;
      return { text, rect };
    };
    const update = () => {
      const info = getSelectionInfo();
      if (!info) {
        setQuoteButton(null);
        return;
      }
      const gap = 8;
      const btnWidth = 150;
      const left = Math.min(
        Math.max(gap, info.rect.left + info.rect.width / 2 - btnWidth / 2),
        Math.max(gap, window.innerWidth - btnWidth - gap),
      );
      const top = Math.max(gap, info.rect.top - 32 - gap);
      setQuoteButton({ text: info.text, x: left, y: top });
    };
    document.addEventListener("selectionchange", update);
    document.addEventListener("mouseup", update);
    document.addEventListener("keyup", update);
    window.addEventListener("resize", () => setQuoteButton(null));
    // Hide on scroll — the anchored position would lie.
    logRef.current?.addEventListener("scroll", () => setQuoteButton(null));
    return () => {
      document.removeEventListener("selectionchange", update);
      document.removeEventListener("mouseup", update);
      document.removeEventListener("keyup", update);
    };
  }, []);
  const appendQuotedSelection = () => {
    if (!quoteButton) return;
    const composer = document.querySelector<HTMLTextAreaElement>(".composer textarea");
    if (!composer) return;
    // Normalize line endings + collapse 3+ blank lines, then prefix
    // each line with `> ` (standard markdown blockquote).  Same
    // transform Hermes uses.
    const normalized = quoteButton.text
      .replace(/\r\n?/g, "\n")
      .replace(/\n{3,}/g, "\n\n")
      .trim();
    const quote = normalized
      .split("\n")
      .map((line) => `> ${line}`)
      .join("\n");
    const current = composer.value || "";
    composer.value = current.trim()
      ? `${current.replace(/\s+$/, "")}\n\n${quote}\n\n`
      : `${quote}\n\n`;
    composer.focus();
    try {
      composer.setSelectionRange(composer.value.length, composer.value.length);
    } catch {
      // old browsers
    }
    composer.dispatchEvent(new Event("input", { bubbles: true }));
    setQuoteButton(null);
    window.getSelection()?.removeAllRanges();
  };

  // Global keyboard shortcuts for the chat page.  Stays out of the
  // way when the user is already typing in a non-composer input
  // (session name, settings field, search box, etc.) so it doesn't
  // eat keystrokes.
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const tag = (target?.tagName || "").toUpperCase();
      const inEditable = tag === "INPUT" || tag === "TEXTAREA" || (target as HTMLElement | null)?.isContentEditable;
      const composer = document.querySelector<HTMLTextAreaElement>(".composer textarea");

      // "/" focuses the composer when not already editing text.
      // Common convention in chat UIs (Slack, Discord, GitHub).
      if (e.key === "/" && !inEditable && composer) {
        e.preventDefault();
        composer.focus();
        return;
      }

      // "Escape" — stop a streaming reply, otherwise clear composer.
      if (e.key === "Escape") {
        if (sending) {
          e.preventDefault();
          cancel();
          return;
        }
        if (inEditable && composer && document.activeElement === composer && composer.value) {
          // The composer is focused with text → clear it.
          // We don't blur so the user can immediately start typing.
          const nativeSetter = Object.getOwnPropertyDescriptor(
            window.HTMLTextAreaElement.prototype, "value",
          )?.set;
          if (nativeSetter) nativeSetter.call(composer, "");
          composer.dispatchEvent(new Event("input", { bubbles: true }));
        }
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [sending, cancel]);

  const activeSession = sessions.find((s) => s.id === activeSessionId);
  const activeLabel = activeSession
    ? `${activeSession.name} (${activeSession.message_count})`
    : sessionsLoading ? "加载对话…" : "新对话";
  const modelUsable = !!status?.model?.usable;
  const modelLabel = status?.model ? (modelUsable ? "智能服务正常" : "智能服务暂不可用") : "智能服务检查中";
  const modelTitle = modelUsable ? "当前有可用模型" : "当前智能服务还没准备好";

  return (
    <section className="page chat-page">
      {/* Compact toolbar — title + mini status + session picker + clear */}
      <header className="chat-toolbar">
        <div className="chat-toolbar-left">
          <span className="chat-toolbar-title">冷小北</span>
          <span className="chat-toolbar-sep">·</span>
          <StatusBadge icon={<PlugZap size={12} />} label={wsConnected ? "在线" : "离线"} ok={wsConnected} />
          <StatusBadge icon={<BrainCircuit size={12} />} label={modelLabel} ok={modelUsable} title={modelTitle} />
          <StatusBadge icon={<CheckCircle2 size={12} />} label="会检查结果" ok title="会记录做了什么、产物在哪里、是否跑通" />
          <ModelSwitcher
            status={llmStatus}
            activeProvider={status?.model?.provider}
            activeModel={status?.model?.model}
            activeUsable={!!status?.model?.usable}
            activeModels={status?.model?.models || []}
            busy={modelSwitching}
            onChange={async (provider, model) => {
              setModelSwitching(true);
              try {
                const res = await fetch(`${apiBase}/api/llm/select`, {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ provider, model }),
                });
                if (!res.ok) throw new Error(await res.text());
                await refreshLlmStatus();
                await refreshStatus();
              } finally {
                setModelSwitching(false);
              }
            }}
          />
          <span className="chat-toolbar-sep">·</span>
          <SessionPicker
            label={activeLabel}
            sessions={sessions}
            activeId={activeSessionId}
            loading={sessionsLoading}
            open={pickerOpen}
            onToggle={() => setPickerOpen((v) => !v)}
            onPick={async (id) => {
              setPickerOpen(false);
              await switchSession(id);
            }}
            onCreate={async () => {
              setPickerOpen(false);
              await createNewSession();
            }}
            onDelete={async (id) => {
              if (!confirm("删除这个会话？删除后无法恢复。")) return;
              await deleteSession(id);
            }}
            onRename={async (id, name) => {
              await renameSession(id, name);
            }}
          />
        </div>
        <BusyInputModeControl value={busyInputMode} onChange={setBusyInputMode} />
        <button className="ghost-button ghost-button-sm" onClick={clear} title="清空当前聊天窗口">
          <RotateCcw size={14} />
          <span>清屏</span>
        </button>
      </header>

      {/* Chat log — takes all remaining vertical space */}
      <div className="chat-log" ref={logRef}>
        {!hasMessages && !sending && (
          <div className="chat-empty">
            <div className="chat-empty-wrapper">
              <div className="chat-empty-avatar">
                <Bot size={32} />
              </div>
              <h2 className="chat-empty-title">想做什么, 直接说</h2>
              <p className="chat-empty-desc">我会动手执行, 做完给你能打开的结果; 没跑通也会讲清楚差哪一步。</p>
              <div className="chat-empty-hints">
                <button
                  className="chat-empty-hint"
                  type="button"
                  onClick={() => void send("帮我查今天最新的 AI 资讯, 挑 5 条值得关注的, 用普通话讲清楚影响")}
                >
                  <Search size={14} />
                  <span>查今天 AI 资讯</span>
                </button>
                <button
                  className="chat-empty-hint"
                  type="button"
                  onClick={() => void send("做一个能直接打开使用的待办清单小工具, 完成后告诉我在哪里打开")}
                >
                  <Terminal size={14} />
                  <span>做待办小工具</span>
                </button>
                <button
                  className="chat-empty-hint"
                  type="button"
                  onClick={() => void send("看一下桌面上的文档, 告诉我哪些对优化冷小北有用")}
                >
                  <BookOpen size={14} />
                  <span>整理桌面文档</span>
                </button>
              </div>
            </div>
          </div>
        )}
        <MessageList messages={listMessages} />
        {draft && <StreamingDraft message={draft} elapsed={elapsed} onCancel={cancel} />}

        {/* Scroll-to-bottom — only when the user is scrolled away
            from the newest message.  Common chat pattern so the user
            doesn't lose the thread of where they were reading. */}
        {scrolledAway && (
          <button
            type="button"
            onClick={scrollToBottom}
            className="scroll-to-bottom"
            title="跳到底部"
            aria-label="跳到底部"
          >
            <ArrowDown size={16} />
            <span>跳到底部</span>
          </button>
        )}

        {/* Selected-text quote button — only when the user has
            actually selected something inside the chat log. */}
        {quoteButton && (
          <button
            type="button"
            className="selected-text-quote-btn"
            style={{ left: quoteButton.x, top: quoteButton.y }}
            onMouseDown={(e) => e.preventDefault() /* don't lose the selection on click */}
            onClick={appendQuotedSelection}
            title="把选中文本作为 markdown 引用追加到 composer"
          >
            <Quote size={11} />
            <span>引用所选</span>
          </button>
        )}
      </div>

      <InputArea sending={sending} onSend={send} />
    </section>
  );
}

// ── Streaming draft ──────────────────────────────────────────────
//
// Renders the in-flight assistant message as a user-facing work status.
// The detailed action trail still exists behind an optional details view, but the default
// view answers the question users actually have: "它现在在干什么?"

function StreamingDraft({ message, elapsed, onCancel }: { message: ChatMessage; elapsed: number; onCancel: () => void }) {
  const streaming = message.streaming;
  const tools = streaming?.tools || [];
  const [toolsOpen, setToolsOpen] = useState(false);
  const hasTools = tools.length > 0;
  const taskContract = streaming?.taskContract;
  const taskAssessment = streaming?.taskAssessment;
  const taskProgress = streaming?.progress;
  const hasText = !!message.text;
  const showFallbackStatus = !taskContract;
  // Phase -> user label. Falls back to elapsed-time hints when the
  // backend has not emitted a progress event yet.
  const phaseLabel = (() => {
    if (taskProgress?.label) return taskProgress.label;
    if (streaming?.phase === "DIAGNOSE") return "正在理解任务";
    if (streaming?.phase === "PLAN") return "正在确认做法";
    if (streaming?.phase === "EXECUTE") return "正在动手处理";
    if (streaming?.phase === "VERIFY") return "正在检查结果";
    if (streaming?.phase === "REFLECT") return "正在整理结果";
    // A tool result is authoritative progress. The initial `start` event may
    // remain in state until the next iteration event, so never let it make an
    // actively working turn look stuck at "正在启动".
    if (hasTools) return "正在继续处理";
    if (streaming?.phase === "start") return "正在准备";
    if (elapsed < 3) return "正在处理";
    if (elapsed < 12) return "正在执行";
    return "仍在执行，复杂任务可能需要更长时间";
  })();

  return (
    <article className="message assistant pending">
      <div className="message-meta">
        <span>冷小北</span>
        <time>
          处理中 · {elapsed}s
        </time>
        {/* Stop button — calls into the store to abort the SSE fetch;
            the backend's `request.is_disconnected()` hook cancels the
            underlying task and the store patches the draft as cancelled. */}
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
      {taskContract && taskContract.kind !== "chat" && (
      <TaskProgressStrip
        contract={taskContract}
        assessment={taskAssessment}
        progress={taskProgress}
        toolCount={tools.length}
      />
      )}
      {hasTools && (
        <div className="tool-details stream-tool-details">
          <button
            type="button"
            className="tool-details-toggle"
            onClick={() => setToolsOpen((v) => !v)}
            aria-expanded={toolsOpen}
          >
            {toolsOpen ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
            处理过程
            <span>已完成 {tools.length} 步</span>
          </button>
          {toolsOpen && (
            <div className="tool-calls-strip">
              {tools.map((t, i) => (
                <StreamingToolBadge key={`${t.name}-${i}`} tool={t} />
              ))}
            </div>
          )}
        </div>
      )}
      {showFallbackStatus && (
        <p style={{ display: "flex", alignItems: "center", gap: 8, margin: "6px 0 0" }}>
          <Bot size={16} />
          <span>
            {phaseLabel}
            {!hasText && !hasTools && (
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
  contract,
  assessment,
  progress,
  toolCount,
}: {
  contract: NonNullable<ChatMessage["streaming"]>["taskContract"];
  assessment?: NonNullable<ChatMessage["streaming"]>["taskAssessment"];
  progress?: NonNullable<ChatMessage["streaming"]>["progress"];
  toolCount: number;
}) {
  if (!contract || contract.kind === "chat") return null;
  const mainLabel = progress?.label || (toolCount > 0 ? "正在继续处理" : streamTaskKindLabel(contract.kind));
  const sideLabel = streamProgressDetail(progress?.detail || contract.objective || "");
  return (
    <div className="task-progress-strip" title="这轮任务正在执行">
      <div className="task-progress-main">
        <BrainCircuit size={13} />
        <strong>当前动作</strong>
        <span>{mainLabel}</span>
      </div>
      <div className="task-progress-side">
        {toolCount > 0 && <span>已完成 {toolCount} 步</span>}
        {sideLabel && <span>{sideLabel}</span>}
        {assessment && (
          <span className={`task-progress-status stream-task-${streamTaskStatusTone(assessment.status)}`}>
            {streamTaskStatusLabel(assessment.status)}
          </span>
        )}
      </div>
    </div>
  );
}

function streamTaskKindLabel(kind: string): string {
  const labels: Record<string, string> = {
    research: "正在查资料",
    local_work: "正在处理本地产物",
    code_work: "正在改代码",
    browser_work: "正在操作浏览器",
    analysis: "正在分析",
    chat: "正在整理回复",
  };
  return labels[kind] || "正在处理任务";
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
  return `目标 · ${compact.length > 46 ? `${compact.slice(0, 45)}…` : compact}`;
}

function streamTaskStatusLabel(status: string): string {
  const labels: Record<string, string> = {
    completed: "已完成",
    answered: "已回答",
    completed_unverified: "待检查",
    incomplete: "没做完整",
    blocked: "卡住了",
    stalled: "没动手",
  };
  return labels[status] || "处理中";
}

function streamTaskStatusTone(status: string): string {
  if (status === "completed" || status === "answered") return "ok";
  if (status === "completed_unverified") return "warn";
  if (status === "stalled" || status === "blocked") return "error";
  return "muted";
}

function StreamingToolBadge({ tool }: { tool: StreamingTool }) {
  const Icon = tool.ok ? CheckCircle2 : XCircle;
  const iconClass = tool.ok ? "tool-status-ok" : "tool-status-err";
  return (
    <div className="tool-call-card stream-tool-badge">
      <div className="tool-call-summary">
        <div className="tool-call-name">
          <Wrench size={13} />
          <span>{toolLabel(tool.name)}</span>
        </div>
        <div className="tool-call-status">
          <Icon size={13} className={iconClass} />
          <span className="tool-result-preview">{tool.ok ? "已完成" : "未完成"}</span>
        </div>
      </div>
    </div>
  );
}

type LlmStatus = {
  primary?: string;
  providers?: Record<string, {
    usable?: boolean;
    healthy?: boolean;
    models?: string[];
    last_error?: string;
  }>;
};

function ModelSwitcher({
  status,
  activeProvider,
  activeModel,
  activeUsable,
  activeModels,
  busy,
  onChange,
}: {
  status: LlmStatus | null;
  activeProvider?: string;
  activeModel?: string;
  activeUsable?: boolean;
  activeModels?: string[];
  busy: boolean;
  onChange: (provider: string, model: string) => Promise<void>;
}) {
  const fromRouter = Object.entries(status?.providers || {}).flatMap(([provider, cfg]) => {
    if (!cfg.usable) return [];
    return (cfg.models || []).map((model) => ({ provider, model }));
  });
  const activeModelList = activeModels || [];
  const fallbackActive = activeUsable && activeProvider
    ? (activeModelList.length ? activeModelList : activeModel ? [activeModel] : []).map((model) => ({
        provider: activeProvider,
        model,
      }))
    : [];
  const seen = new Set<string>();
  const usableModels = [...fromRouter, ...fallbackActive].filter((item) => {
    const key = `${item.provider}::${item.model}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
  const value = usableModels.some((m) => m.provider === activeProvider && m.model === activeModel)
    ? `${activeProvider}::${activeModel}`
    : "";

  return (
    <select
      className="model-switcher"
      value={value}
      disabled={busy || usableModels.length === 0}
      title={usableModels.length ? "切换到已实测可用的模型" : "没有已实测可用的模型"}
      onChange={(event) => {
        const [provider, model] = event.target.value.split("::");
        if (provider && model) void onChange(provider, model);
      }}
    >
      {usableModels.length === 0 ? (
        <option value="">无可用模型</option>
      ) : (
        usableModels.map((item) => (
          <option key={`${item.provider}:${item.model}`} value={`${item.provider}::${item.model}`}>
            {modelOptionLabel(item.provider, item.model)}
          </option>
        ))
      )}
    </select>
  );
}

function modelOptionLabel(provider: string, model: string): string {
  const providerLabels: Record<string, string> = {
    minimax: "MiniMax",
    "minimax-cn": "MiniMax",
    xiaomi: "MiMo",
    "xiaomi-cn": "MiMo",
    openai: "OpenAI",
    anthropic: "Claude",
  };
  const providerLabel = providerLabels[provider] || provider;
  return `${providerLabel} · ${model}`;
}

function StatusBadge({ icon, label, ok = true, title }: { icon: ReactNode; label: string; ok?: boolean; title?: string }) {
  return (
    <span className={`status-badge ${ok ? "" : "status-badge-warn"}`} title={title}>
      {icon}
      <span>{label}</span>
    </span>
  );
}

// ── Session picker — small dropdown showing all stored sessions ─
// Backend SessionManager already persists rows in chat_sessions, so
// every session here survives a backend restart.  Clicking one calls
// switchSession which (a) POSTs is_active to backend (b) replaces the
// local message log with that session's history.

import type { SessionSummary } from "../stores/chatStore";

function SessionPicker({
  label,
  sessions,
  activeId,
  loading,
  open,
  onToggle,
  onPick,
  onCreate,
  onDelete,
  onRename,
}: {
  label: string;
  sessions: SessionSummary[];
  activeId: string | null;
  loading: boolean;
  open: boolean;
  onToggle: () => void;
  onPick: (id: string) => void | Promise<void>;
  onCreate: () => void | Promise<void>;
  onDelete: (id: string) => void | Promise<void>;
  onRename: (id: string, name: string) => Promise<void>;
}) {
  return (
    <div style={{ position: "relative", display: "inline-flex" }}>
      <button
        type="button"
        className="status-badge"
        onClick={onToggle}
        title="切换 / 新建 / 删除 会话"
        style={{ cursor: "pointer" }}
      >
        <MessageSquare size={12} />
        <span>{label}</span>
        <span style={{ opacity: 0.5, marginLeft: 2 }}>▾</span>
      </button>
      {open && (
        <>
          {/* click-outside catcher */}
          <div
            onClick={onToggle}
            style={{ position: "fixed", inset: 0, zIndex: 49 }}
          />
          <div
            style={{
              position: "absolute",
              top: "100%",
              left: 0,
              marginTop: 4,
              minWidth: 280,
              maxHeight: "60vh",
              overflow: "auto",
              background: "var(--c-surface)",
              border: "1px solid var(--c-border)",
              borderRadius: 6,
              boxShadow: "0 4px 14px rgba(0,0,0,0.25)",
              zIndex: 50,
              padding: 4,
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <button
              type="button"
              onClick={() => void onCreate()}
              className="btn-sm"
              style={{
                width: "100%",
                justifyContent: "flex-start",
                color: "#8fffd7",
                marginBottom: 4,
              }}
            >
              <Plus size={12} /> 新建会话
            </button>
            {loading && <div className="empty" style={{ padding: 6 }}>加载中…</div>}
            {!loading && sessions.length === 0 && (
              <div className="empty" style={{ padding: 6 }}>没有会话</div>
            )}
            {sessions.map((s) => {
              const isActive = s.id === activeId;
              return (
                <SessionRow
                  key={s.id}
                  session={s}
                  isActive={isActive}
                  onPick={onPick}
                  onDelete={onDelete}
                  onRename={onRename}
                />
              );
            })}
          </div>
        </>
      )}
    </div>
  );
}

// ── Session row with inline rename ───────────────────────────────
// Click the pencil icon to swap the name for an input; Enter / blur
// saves, Escape cancels.  The store's renameSession is optimistic,
// so the user sees the new name immediately even on a slow backend.

function SessionRow({
  session,
  isActive,
  onPick,
  onDelete,
  onRename,
}: {
  session: SessionSummary;
  isActive: boolean;
  onPick: (id: string) => void | Promise<void>;
  onDelete: (id: string) => void | Promise<void>;
  onRename: (id: string, name: string) => Promise<void>;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(session.name);
  const [saving, setSaving] = useState(false);

  // If the session list refreshes (e.g. after a successful rename
  // round-trip), keep the draft in sync so the input doesn't show a
  // stale name when the user re-opens edit mode.
  useEffect(() => {
    if (!editing) setDraft(session.name);
  }, [session.name, editing]);

  const commit = async () => {
    const trimmed = draft.trim();
    if (!trimmed || trimmed === session.name) {
      setEditing(false);
      setDraft(session.name);
      return;
    }
    setSaving(true);
    try {
      await onRename(session.id, trimmed);
    } catch {
      // store already rolled back; just exit edit mode
    } finally {
      setSaving(false);
      setEditing(false);
    }
  };

  return (
    <div
      style={{
        display: "flex",
        alignItems: "center",
        gap: 4,
        padding: "4px 6px",
        borderRadius: 4,
        background: isActive ? "rgba(143,255,215,0.1)" : "transparent",
      }}
    >
      {editing ? (
        <input
          type="text"
          autoFocus
          value={draft}
          maxLength={80}
          disabled={saving}
          onChange={(e) => setDraft(e.target.value)}
          onBlur={() => void commit()}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              void commit();
            } else if (e.key === "Escape") {
              e.preventDefault();
              setDraft(session.name);
              setEditing(false);
            }
          }}
          onClick={(e) => e.stopPropagation()}
          style={{
            flex: 1,
            fontSize: 12,
            padding: "2px 4px",
            background: "var(--c-bg)",
            color: "var(--c-text)",
            border: "1px solid var(--c-accent)",
            borderRadius: 3,
          }}
        />
      ) : (
        <button
          type="button"
          onClick={() => void onPick(session.id)}
          title={`创建于 ${new Date(session.created_at * 1000).toLocaleString()}`}
          style={{
            flex: 1,
            background: "transparent",
            border: "none",
            color: "inherit",
            cursor: "pointer",
            textAlign: "left",
            fontSize: 12,
            padding: "2px 4px",
          }}
        >
          {isActive && <span style={{ color: "#8fffd7", marginRight: 4 }}>●</span>}
          {session.name}
          <span style={{ opacity: 0.5, marginLeft: 6 }}>· {session.message_count} 条</span>
        </button>
      )}
      <button
        type="button"
        onClick={(e) => {
          e.stopPropagation();
          setEditing(true);
        }}
        className="btn-sm"
        title="重命名"
        style={{ color: "var(--c-text-muted)", padding: "2px 4px" }}
      >
        <Pencil size={10} />
      </button>
      <button
        type="button"
        onClick={(e) => {
          e.stopPropagation();
          void onDelete(session.id);
        }}
        className="btn-sm"
        title="删除这个会话(历史也清除)"
        style={{ color: "#ff6b6b", padding: "2px 4px" }}
      >
        <Trash2 size={10} />
      </button>
    </div>
  );
}

// ── Busy input mode toggle ──────────────────────────────────────
// Only expose modes that actually work.  Mid-flight message injection
// needs backend support before it earns a UI entry.

function BusyInputModeControl({
  value,
  onChange,
}: {
  value: "queue" | "interrupt";
  onChange: (mode: "queue" | "interrupt") => void;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  // Close on outside click — same pattern as SessionPicker.
  useEffect(() => {
    if (!open) return;
    const onDoc = (e: MouseEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, [open]);

  const LABEL: Record<typeof value, string> = {
    queue: "排队",
    interrupt: "打断",
  };
  const TITLE: Record<typeof value, string> = {
    queue: "新消息排队等当前回复完成",
    interrupt: "新消息立即打断当前回复",
  };

  return (
    <div ref={ref} style={{ position: "relative", display: "inline-flex" }}>
      <button
        type="button"
        className="status-badge"
        onClick={() => setOpen((v) => !v)}
        title={TITLE[value]}
        style={{ cursor: "pointer" }}
      >
        <span style={{ opacity: 0.6, fontSize: 11 }}>新消息:</span>
        <span style={{ marginLeft: 2 }}>{LABEL[value]}</span>
        <span style={{ opacity: 0.5, marginLeft: 2 }}>▾</span>
      </button>
      {open && (
        <div
          style={{
            position: "absolute",
            top: "100%",
            right: 0,
            marginTop: 4,
            minWidth: 200,
            background: "var(--c-surface)",
            border: "1px solid var(--c-border)",
            borderRadius: 6,
            boxShadow: "0 4px 14px rgba(0,0,0,0.25)",
            zIndex: 50,
            padding: 4,
          }}
        >
          {(["queue", "interrupt"] as const).map((mode) => {
            const active = value === mode;
            return (
              <button
                key={mode}
                type="button"
                onClick={() => {
                  onChange(mode);
                  setOpen(false);
                }}
                title={TITLE[mode]}
                style={{
                  width: "100%",
                  textAlign: "left",
                  padding: "6px 8px",
                  fontSize: 12,
                  background: active ? "rgba(143,255,215,0.12)" : "transparent",
                  color: "var(--c-text)",
                  border: "none",
                  borderRadius: 4,
                  cursor: "pointer",
                  display: "flex",
                  flexDirection: "column",
                  gap: 2,
                  alignItems: "flex-start",
                }}
              >
                <strong style={{ fontSize: 12 }}>{LABEL[mode]}</strong>
                <small style={{ opacity: 0.7, fontSize: 11, fontWeight: 400 }}>
                  {mode === "queue" && "新消息进入队列,等当前回复完成再发"}
                  {mode === "interrupt" && "新消息立刻打断当前回复(老行为)"}
                </small>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
