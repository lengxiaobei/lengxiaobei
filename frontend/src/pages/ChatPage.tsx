import { Activity, Archive, ArchiveRestore, Bot, BrainCircuit, CheckCircle2, FileText, FolderOpen, ListChecks, Pencil, PlugZap, Plus, Quote, RotateCcw, Search, Terminal, Trash2, ArrowDown } from "lucide-react";
import type { ReactNode } from "react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { InputArea } from "../components/Chat/InputArea";
import { MessageList } from "../components/Chat/MessageList";
import { ModelSwitcher, type LlmStatus } from "../components/Chat/ModelSwitcher";
import { StreamingDraft } from "../components/Chat/StreamingDraft";
import { apiJson } from "../api/client";
import { useChatStore } from "../stores/chatStore";
import { useSystemStore } from "../stores/systemStore";
import type { ChatMessage, SessionSummary } from "../stores/chatStore";

export function ChatPage() {
  const {
    messages, sending, send, clear, cancel,
    sessions, activeSessionId, sessionsLoading,
    loadSessions, switchSession, createNewSession, archiveSession, restoreSession, deleteSession, renameSession,
    showArchived, setShowArchived,
    busyInputMode, setBusyInputMode,
  } = useChatStore();
  const { status, wsConnected, apiBase, refreshStatus } = useSystemStore();
  const logRef = useRef<HTMLDivElement>(null);
  const hasMessages = messages.length > 0;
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
  const latestTaskMessage = useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i--) {
      const message = messages[i];
      if (message.role === "assistant" && message.taskRun) return message;
    }
    return null;
  }, [messages]);
  const latestUserText = useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i--) {
      const message = messages[i];
      if (message.role === "user") return message.text;
    }
    return "";
  }, [messages]);

  useEffect(() => {
    logRef.current?.scrollTo({ top: logRef.current.scrollHeight, behavior: "smooth" });
    // New content arrived → reset the "scrolled away" flag.
    setScrolledAway(false);
  }, [messages, sending, draft?.streaming?.completedSteps, draft?.text]);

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

  // Selected-text quote reply. When the user selects message text,
  // a floating "引用所选" button appends a markdown quote to the
  // composer. The assistant sees normal inline text without any
  // client_id round-trip, schema field, or id tracking.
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
    // each line with `> ` as a standard markdown blockquote.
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
  const assistantState = sending ? "执行中" : modelUsable ? "待命" : "模型检查中";

  return (
    <section className="page chat-page">
      <header className="workbench-hero">
        <div className="workbench-identity">
          <div className={`assistant-status-icon ${sending ? "assistant-status-icon-busy" : ""}`}>
            <Bot size={20} />
          </div>
          <div>
            <span className="workbench-kicker">本地执行工作台</span>
            <h1>冷小北</h1>
            <p>当前会话、模型、执行状态都在这里。</p>
          </div>
        </div>
        <div className="workbench-controls">
          <div className="workbench-status-strip">
            <StatusBadge icon={<Activity size={12} />} label={assistantState} ok={modelUsable || sending} />
            <StatusBadge icon={<PlugZap size={12} />} label={wsConnected ? "在线" : "离线"} ok={wsConnected} />
            <StatusBadge icon={<BrainCircuit size={12} />} label={modelLabel} ok={modelUsable} title={modelTitle} />
          </div>
          <div className="workbench-control-row">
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
                  await apiJson("/api/llm/select", {
                    method: "POST",
                    body: JSON.stringify({ provider, model }),
                  }, apiBase);
                  await refreshLlmStatus();
                  await refreshStatus();
                } finally {
                  setModelSwitching(false);
                }
              }}
            />
            <BusyInputModeControl value={busyInputMode} onChange={setBusyInputMode} />
            <button className="ghost-button ghost-button-sm" onClick={clear} title="清空当前聊天窗口">
              <RotateCcw size={14} />
              <span>清屏</span>
            </button>
          </div>
        </div>
      </header>

      <div className="chat-session-shell">
        <SessionPanel
          sessions={sessions}
          activeId={activeSessionId}
          loading={sessionsLoading}
          sending={sending}
          showArchived={showArchived}
          onPick={switchSession}
          onCreate={createNewSession}
          onToggleArchived={setShowArchived}
          onArchive={archiveSession}
          onRestore={restoreSession}
          onDelete={async (id) => {
            if (!confirm("删除这个会话？删除后无法恢复。")) return;
            await deleteSession(id);
          }}
          onRename={renameSession}
        />

        <div className="chat-thread">
          <div className="chat-context-bar">
            <div>
              <span>当前会话</span>
              <strong>{activeSession?.name || activeLabel}</strong>
            </div>
            <small>
              {activeSession ? `${activeSession.message_count} 条` : "未选择"}
            </small>
          </div>

          <div className="chat-log" ref={logRef}>
            {!hasMessages && !sending && (
              <div className="chat-empty">
                <div className="chat-empty-wrapper command-deck">
                  <div className="chat-empty-avatar">
                    <Bot size={32} />
                  </div>
                  <h2 className="chat-empty-title">准备接任务</h2>
                  <p className="chat-empty-desc">先从一个可验证的小任务开始。</p>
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
                      onClick={() => void send("做一个能直接打开使用的本地小工具, 完成后告诉我在哪里打开")}
                    >
                      <Terminal size={14} />
                      <span>做本地小工具</span>
                    </button>
                    <button
                      className="chat-empty-hint"
                      type="button"
                      onClick={() => void send("检查这个项目现在为什么不好用, 给我一份能执行的改造清单")}
                    >
                      <FolderOpen size={14} />
                      <span>检查项目体验</span>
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
        </div>

        <WorkbenchPanel
          activeSession={activeSession}
          sending={sending}
          elapsed={elapsed}
          modelUsable={modelUsable}
          draft={draft}
          latestTaskMessage={latestTaskMessage}
          latestUserText={latestUserText}
          onSend={send}
        />
      </div>
    </section>
  );
}

function StatusBadge({ icon, label, ok = true, title }: { icon: ReactNode; label: string; ok?: boolean; title?: string }) {
  return (
    <span className={`status-badge ${ok ? "" : "status-badge-warn"}`} title={title}>
      {icon}
      <span>{label}</span>
    </span>
  );
}

function WorkbenchPanel({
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
  onSend: (text: string) => Promise<void>;
}) {
  const streaming = draft?.streaming;
  const taskRun = streaming?.taskRun || latestTaskMessage?.taskRun;
  const completedSteps = streaming?.completedSteps || 0;
  const progressLabel = streaming?.progress?.label || streaming?.progress?.detail || "";
  const objective = taskRun?.objective || latestUserText || activeSession?.name || "等待新任务";
  const statusLabel = sending ? `执行 ${elapsed}s` : taskRun ? workbenchStatusLabel(taskRun.status) : modelUsable ? "可以派活" : "模型检查中";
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
          <div className={`delivery-status delivery-status-${deliveryTone(taskRun.status)}`}>
            <strong>{taskRun.presentation?.headline || workbenchStatusLabel(taskRun.status)}</strong>
            <span>{taskRun.presentation?.detail || taskRun.user_result || taskRun.verification?.summary || "结果已记录在当前会话。"}</span>
          </div>
          <WorkbenchEvidence taskRun={taskRun} />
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
            <button type="button" onClick={() => void onSend("把当前项目当成产品看, 找出最影响用户体感的 3 个问题, 按优先级给改造方案")}>
              <FolderOpen size={13} />
              <span>产品体检</span>
            </button>
            <button type="button" onClick={() => void onSend("帮我启动并检查冷小北本地应用, 如果页面不对就直接指出哪里不对")}>
              <Activity size={13} />
              <span>启动检查</span>
            </button>
            <button type="button" onClick={() => void onSend("跑一次前后端核心路径检查, 只保留能复现的失败和下一步修复建议")}>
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

function WorkbenchNextActions({
  taskRun,
  onSend,
}: {
  taskRun: NonNullable<ChatMessage["taskRun"]>;
  onSend: (text: string) => Promise<void>;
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
            onClick={() => void onSend(buildFollowupPrompt(taskRun, label, path))}
          >
            <span>{label}</span>
            {path && <small>{shortWorkbenchPath(path)}</small>}
          </button>
        );
      })}
    </div>
  );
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

function deliveryTone(status: string | undefined): "ok" | "warn" | "error" {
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

// ── Session panel ────────────────────────────────────────────────
// Keep session boundaries visible.  Hidden dropdowns made it too easy
// to keep typing into a long stale context.

function SessionPanel({
  sessions,
  activeId,
  loading,
  sending,
  showArchived,
  onPick,
  onCreate,
  onToggleArchived,
  onArchive,
  onRestore,
  onDelete,
  onRename,
}: {
  sessions: SessionSummary[];
  activeId: string | null;
  loading: boolean;
  sending: boolean;
  showArchived: boolean;
  onPick: (id: string) => void | Promise<void>;
  onCreate: () => void | Promise<void>;
  onToggleArchived: (show: boolean) => void;
  onArchive: (id: string) => void | Promise<void>;
  onRestore: (id: string) => void | Promise<void>;
  onDelete: (id: string) => void | Promise<void>;
  onRename: (id: string, name: string) => Promise<void>;
}) {
  return (
    <aside className="session-panel">
      <div className="session-panel-head">
        <div>
          <span>会话</span>
          <strong>{sessions.length}</strong>
        </div>
        <button
          type="button"
          onClick={() => void onCreate()}
          className="session-icon-button"
          title="新建会话"
          aria-label="新建会话"
          disabled={sending}
        >
          <Plus size={14} />
        </button>
      </div>
      <div className="session-panel-tabs" role="group" aria-label="会话筛选">
        <button
          type="button"
          className={!showArchived ? "active" : ""}
          onClick={() => onToggleArchived(false)}
        >
          当前
        </button>
        <button
          type="button"
          className={showArchived ? "active" : ""}
          onClick={() => onToggleArchived(true)}
        >
          归档
        </button>
      </div>
      <div className="session-list">
        {loading && <div className="session-empty">加载中…</div>}
        {!loading && sessions.length === 0 && (
          <div className="session-empty">{showArchived ? "没有归档会话" : "没有会话"}</div>
        )}
        {sessions.map((s) => {
          const isActive = s.id === activeId;
          return (
            <SessionRow
              key={s.id}
              session={s}
              isActive={isActive}
              disabled={sending}
              archived={!!s.archived}
              onPick={onPick}
              onArchive={onArchive}
              onRestore={onRestore}
              onDelete={onDelete}
              onRename={onRename}
            />
          );
        })}
      </div>
    </aside>
  );
}

// ── Session row with inline rename ───────────────────────────────
// Click the pencil icon to swap the name for an input; Enter / blur
// saves, Escape cancels.  The store's renameSession is optimistic,
// so the user sees the new name immediately even on a slow backend.

function SessionRow({
  session,
  isActive,
  disabled,
  archived,
  onPick,
  onArchive,
  onRestore,
  onDelete,
  onRename,
}: {
  session: SessionSummary;
  isActive: boolean;
  disabled: boolean;
  archived: boolean;
  onPick: (id: string) => void | Promise<void>;
  onArchive: (id: string) => void | Promise<void>;
  onRestore: (id: string) => void | Promise<void>;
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
    <div className={`session-row ${isActive ? "session-row-active" : ""} ${archived ? "session-row-archived" : ""}`}>
      {editing ? (
        <input
          className="session-rename-input"
          type="text"
          autoFocus
          value={draft}
          maxLength={80}
          disabled={saving || disabled}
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
        />
      ) : (
        <button
          type="button"
          className="session-row-main"
          onClick={() => void onPick(session.id)}
          title={`创建于 ${new Date(session.created_at * 1000).toLocaleString()}`}
          disabled={disabled || archived}
        >
          {isActive && <span className="session-active-dot">●</span>}
          <span className="session-row-name">{session.name}</span>
          <span className="session-row-count">{session.message_count}</span>
        </button>
      )}
      <button
        type="button"
        onClick={(e) => {
          e.stopPropagation();
          setEditing(true);
        }}
        className="session-icon-button"
        title="重命名"
        disabled={disabled || archived}
      >
        <Pencil size={10} />
      </button>
      {archived ? (
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            void onRestore(session.id);
          }}
          className="session-icon-button"
          title="恢复会话"
          disabled={disabled}
        >
          <ArchiveRestore size={10} />
        </button>
      ) : (
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            void onArchive(session.id);
          }}
          className="session-icon-button"
          title="归档会话"
          disabled={disabled}
        >
          <Archive size={10} />
        </button>
      )}
      <button
        type="button"
        onClick={(e) => {
          e.stopPropagation();
          void onDelete(session.id);
        }}
        className="session-icon-button session-delete-button"
        title="删除这个会话(历史也清除)"
        disabled={disabled}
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

  // Close on outside click.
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
