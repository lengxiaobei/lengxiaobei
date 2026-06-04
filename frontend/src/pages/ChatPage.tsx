import { Bot, BrainCircuit, PlugZap, RotateCcw, Search, Terminal, BookOpen } from "lucide-react";
import type { ReactNode } from "react";
import { useEffect, useRef, useState } from "react";
import { InputArea } from "../components/Chat/InputArea";
import { MessageList } from "../components/Chat/MessageList";
import { useChatStore } from "../stores/chatStore";
import { useSystemStore } from "../stores/systemStore";

export function ChatPage() {
  const { messages, sending, send, clear } = useChatStore();
  const { status, wsConnected } = useSystemStore();
  const logRef = useRef<HTMLDivElement>(null);
  const hasMessages = messages.length > 0;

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

  useEffect(() => {
    logRef.current?.scrollTo({ top: logRef.current.scrollHeight, behavior: "smooth" });
  }, [messages, sending]);

  return (
    <section className="page chat-page">
      {/* Compact toolbar — title + mini status + clear */}
      <header className="chat-toolbar">
        <div className="chat-toolbar-left">
          <span className="chat-toolbar-title">冷小北</span>
          <span className="chat-toolbar-sep">·</span>
          <StatusBadge icon={<PlugZap size={12} />} label={wsConnected ? "在线" : "离线"} ok={wsConnected} />
          <StatusBadge icon={<BrainCircuit size={12} />} label={status?.model?.model || "…"} ok={!!status?.model?.api_key_configured} />
        </div>
        <button className="ghost-button ghost-button-sm" onClick={clear} title="清空消息">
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
              <h2 className="chat-empty-title">你好, 我是冷小北</h2>
              <p className="chat-empty-desc">下方输入问题，我会用记忆、工具和技能来回答</p>
              <div className="chat-empty-hints">
                <div className="chat-empty-hint">
                  <Search size={14} />
                  <span>搜索记忆</span>
                </div>
                <div className="chat-empty-hint">
                  <Terminal size={14} />
                  <span>执行工具</span>
                </div>
                <div className="chat-empty-hint">
                  <BookOpen size={14} />
                  <span>调用技能</span>
                </div>
              </div>
            </div>
          </div>
        )}
        <MessageList messages={messages} />
        {sending && (
          <article className="message assistant pending">
            <div className="message-meta">
              <span>冷小北</span>
              <time>执行中 · {elapsed}s</time>
            </div>
            <p style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <Bot size={16} />
              <span>
                {elapsed < 5 ? "正在处理" : elapsed < 15 ? "正在调用工具" : "仍在执行，复杂任务可能需要更长时间"}
                <span style={{ opacity: 0.6 }}> · 可在「轨迹」页查看详细执行过程</span>
              </span>
            </p>
          </article>
        )}
      </div>

      <InputArea sending={sending} onSend={send} />
    </section>
  );
}

function StatusBadge({ icon, label, ok = true }: { icon: ReactNode; label: string; ok?: boolean }) {
  return (
    <span className={`status-badge ${ok ? "" : "status-badge-warn"}`}>
      {icon}
      <span>{label}</span>
    </span>
  );
}
