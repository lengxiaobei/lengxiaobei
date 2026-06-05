import { create } from "zustand";
import { apiJson, streamSse, SseError, ApiError } from "../api/client";

export type ToolCall = {
  name: string;
  args: Record<string, unknown>;
  result?: Record<string, unknown>;
};

/** A live tool call streamed from `/api/conversations/stream`. */
export type StreamingTool = {
  name: string;
  args_preview?: string;
  ok: boolean;
  elapsed_ms?: number;
  result_preview?: string;
};

/** Progressive state attached to a message while a turn is still streaming. */
export type StreamingState = {
  phase?: string;
  /** Latest round counter from `turn.iteration`. */
  iteration?: number;
  /** SKILL.md playbooks the backend matched for this turn. */
  skillHits?: string[];
  /** Tools executed so far, in arrival order. */
  tools: StreamingTool[];
};

export type ChatMessage = {
  id: string;
  role: "user" | "assistant";
  text: string;
  createdAt: number;
  /** Structured plan from the backend commander. */
  plan?: {
    intent: string;
    tool: string | null;
    args: Record<string, unknown>;
    reason: string;
  };
  /** Tool calls the agent made (from agent loop). */
  toolCalls?: ToolCall[];
  iterations?: number;
  elapsedMs?: number;
  /** Trace run ID for linking to the trace page. */
  runId?: string;
  /**
   * Present ONLY while a turn is streaming.  Cleared on the `done` event.
   * The ChatPage renders these fields progressively; once streaming is
   * cleared the message is treated as a normal completed reply.
   */
  streaming?: StreamingState;
};

export type SessionSummary = {
  id: string;
  name: string;
  agent_id: string;
  message_count: number;
  context_tokens: number;
  max_context_tokens: number;
  created_at: number;
  updated_at: number;
  is_active: boolean;
  compaction_count: number;
};

type ChatStore = {
  messages: ChatMessage[];
  sending: boolean;
  // Session state mirrors backend SessionManager.  The active session
  // is whichever one Commander.handle_message picks up via
  // session_manager.get_or_create() — keeping these aligned on the
  // frontend is what makes "switch session" mean anything.
  sessions: SessionSummary[];
  activeSessionId: string | null;
  sessionsLoading: boolean;
  // How to handle a new send while one is already in flight.
  //   "queue"     — keep the in-flight stream running, append the new
  //                 message to the per-session queue, drain in order on done.
  //   "interrupt"  — abort the in-flight stream and start the new one
  //                 immediately (the old behaviour).
  //   "steer"     — keep the in-flight stream running AND inject the new
  //                 message into its context.  Not implemented yet; the
  //                 UI shows it as a planned option so the contract is
  //                 already understood.
  busyInputMode: "queue" | "interrupt" | "steer";
  setBusyInputMode: (mode: "queue" | "interrupt" | "steer") => void;
  // Per-session FIFO queue of messages waiting to be sent.  Keyed by
  // session id so switching sessions mid-stream doesn't interleave
  // messages from two contexts.
  queueBySession: Record<string, QueuedMessage[]>;
  // The visible message list is the regular messages PLUS the queued
  // entries rendered as dimmed placeholder rows.  These accessors
  // keep that rendering in one place.
  removeQueued: (queueId: string, sessionId?: string) => void;
  send: (text: string) => Promise<void>;
  cancel: () => void;
  clear: () => void;
  loadSessions: () => Promise<void>;
  switchSession: (sessionId: string) => Promise<void>;
  createNewSession: (name?: string) => Promise<void>;
  deleteSession: (sessionId: string) => Promise<void>;
  renameSession: (sessionId: string, name: string) => Promise<void>;
  regenerate: () => Promise<void>;
  editUserAndResend: (messageId: string, newText: string) => Promise<void>;
};

/** A message parked in the per-session queue.  Same shape Hermes
 *  uses: a text + an id so the placeholder row can be cancelled
 *  individually. */
export type QueuedMessage = {
  id: string;
  text: string;
};

// Generate ids that match the backend's ``client_id`` convention
// (``u-<uuid>`` for user, ``a-<uuid>`` for assistant). Same id space
// lets optimistic messages and backend history keep stable identity.
function makeClientId(role: "user" | "assistant"): string {
  const prefix = role === "user" ? "u-" : "a-";
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return prefix + crypto.randomUUID().replace(/-/g, "");
  }
  return prefix + Math.random().toString(16).slice(2) + Date.now().toString(16);
}

function makeMessage(role: ChatMessage["role"], text: string, extra?: Partial<ChatMessage>): ChatMessage {
  return {
    id: extra?.id ?? makeClientId(role),
    role,
    text,
    createdAt: extra?.createdAt ?? Date.now(),
    ...extra,
  };
}

type ConversationResponse = {
  status: string;
  result: {
    text: string;
    plan?: ChatMessage["plan"];
    tool_calls?: ToolCall[];
    iterations?: number;
    elapsed_ms?: number;
    run_id?: string;
    skill_hits?: string[];
  };
};

// Single-flight send: a new send aborts the previous in-flight stream.
// This is what makes "send → switch tab → come back → see fresh state"
// land on the new turn rather than getting clobbered by a late stream
// from a cancelled request.
let activeAbort: AbortController | null = null;
let activeAbortDraftId: string | null = null;

// ── Persistence ─────────────────────────────────────────────────
const STORAGE_KEY = "lengxiaobei-chat-messages";
const BUSY_MODE_KEY = "lengxiaobei-busy-input-mode";
const MAX_PERSISTED = 100;

function loadBusyInputMode(): "queue" | "interrupt" | "steer" {
  try {
    const raw = localStorage.getItem(BUSY_MODE_KEY);
    if (raw === "queue" || raw === "interrupt" || raw === "steer") return raw;
  } catch {
    // ignore
  }
  // Default to queue — the least destructive option.  Hermes does the
  // same (queue is the default in its settings UI).
  return "queue";
}

function saveBusyInputMode(mode: "queue" | "interrupt" | "steer") {
  try {
    localStorage.setItem(BUSY_MODE_KEY, mode);
  } catch {
    // quota / private mode — silently ignore
  }
}

function loadMessages(): ChatMessage[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed.slice(-MAX_PERSISTED) : [];
  } catch {
    return [];
  }
}

function saveMessages(messages: ChatMessage[]) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(messages.slice(-MAX_PERSISTED)));
  } catch {
    // quota exceeded or private browsing — silently skip
  }
}

export const useChatStore = create<ChatStore>((set, get) => ({
  messages: loadMessages(),
  sending: false,
  sessions: [],
  activeSessionId: null,
  sessionsLoading: false,
  busyInputMode: loadBusyInputMode(),
  queueBySession: {},
  send: async (text) => {
    const trimmed = text.trim();
    if (!trimmed) return;

    // Queue mode must run before touching the active AbortController:
    // the whole point is to leave the in-flight stream alive and park
    // the new message for FIFO drain.
    if (get().sending && get().busyInputMode === "queue" && get().activeSessionId) {
      const qid = `q-${Math.random().toString(16).slice(2)}${Date.now().toString(16)}`;
      const sid = get().activeSessionId!;
      set((s) => ({
        queueBySession: {
          ...s.queueBySession,
          [sid]: [...(s.queueBySession[sid] || []), { id: qid, text: trimmed }],
        },
      }));
      return;
    }

    // Cancel any in-flight stream — the new turn supersedes it.
    // Mark the previous draft as cancelled so the UI doesn't keep
    // showing a stale "执行中" bubble for a turn we no longer care about.
    if (activeAbort) {
      activeAbort.abort();
      const oldDraftId = activeAbortDraftId;
      activeAbort = null;
      activeAbortDraftId = null;
      if (oldDraftId) {
        const cur = get().messages;
        const idx = cur.findIndex((m) => m.id === oldDraftId);
        if (idx >= 0 && cur[idx].streaming) {
          const draft = cur[idx];
          const suffix = draft.text ? "\n\n（已中断）" : "（已中断）";
          const next = cur.slice();
          next[idx] = { ...draft, text: draft.text + suffix, streaming: undefined };
          set({ messages: next });
          saveMessages(next);
        }
      }
    }
    const abort = new AbortController();
    activeAbort = abort;

    const userMsg = makeMessage("user", trimmed);

    // Draft placeholder rendered as the in-progress assistant message.
    // It owns its own id so the streaming handlers can find and patch it
    // without re-rendering the rest of the message list.
    const draftId = `assistant-draft-${Date.now()}-${Math.random().toString(16).slice(2)}`;
    const draft: ChatMessage = {
      id: draftId,
      role: "assistant",
      text: "",
      createdAt: Date.now(),
      streaming: { tools: [] },
    };
    const baseMessages = [...get().messages, userMsg, draft];
    set({ sending: true, messages: baseMessages });
    saveMessages(baseMessages);
    activeAbortDraftId = draftId;

    // Patch helpers — every event mutates the draft in place.
    const patchDraft = (patch: (m: ChatMessage) => ChatMessage) => {
      const cur = get().messages;
      const idx = cur.findIndex((m) => m.id === draftId);
      if (idx < 0) return;
      const next = cur.slice();
      next[idx] = patch(next[idx]);
      set({ messages: next });
    };

    let finalTextFromStream: string | null = null;
    let fellBack = false;

    try {
      await streamSse(
        "/api/conversations/stream",
        {
          message: trimmed,
          channel: "web",
          // Send the locally-generated client_id so the server stores
          // the message under the SAME id the optimistic placeholder
          // already shows.  Backend may keep that id in history even
          // though the UI now uses markdown selected-text quotes.
          client_id: userMsg.id,
        },
        {
          start: (p) =>
            patchDraft((m) => ({
              ...m,
              streaming: { ...(m.streaming || { tools: [] }), phase: "start", skillHits: (p.matched_skills as string[]) || [] },
            })),
          iter: (p) =>
            patchDraft((m) => ({
              ...m,
              streaming: {
                ...(m.streaming || { tools: [] }),
                phase: (p.phase as string) || m.streaming?.phase,
                iteration: (p.round as number) ?? m.streaming?.iteration,
              },
            })),
          tool: (p) =>
            patchDraft((m) => {
              const cur = m.streaming || { tools: [] };
              return {
                ...m,
                streaming: {
                  ...cur,
                  tools: [
                    ...cur.tools,
                    {
                      name: (p.name as string) || "?",
                      args_preview: (p.args_preview as string) || "",
                      ok: p.ok !== false,
                      elapsed_ms: typeof p.elapsed_ms === "number" ? p.elapsed_ms : undefined,
                      result_preview: (p.result_preview as string) || "",
                    },
                  ],
                },
              };
            }),
          text: (p) => {
            const t = (p.text as string) || "";
            if (t) {
              finalTextFromStream = t;
              patchDraft((m) => ({ ...m, text: t }));
            }
          },
          done: (p) => {
            const finalText = (p.text as string) || finalTextFromStream || "没有返回内容";
            patchDraft((m) => ({
              ...m,
              text: finalText,
              plan: (p.plan as ChatMessage["plan"]) ?? m.plan,
              toolCalls: (p.tool_calls as ToolCall[] | undefined) ??
                (m.streaming?.tools || []).map((t) => ({
                  name: t.name,
                  args: {},
                  result: { preview: t.result_preview, ok: t.ok, elapsed_ms: t.elapsed_ms },
                })),
              iterations: (p.iterations as number | undefined) ?? m.streaming?.iteration ?? m.iterations,
              elapsedMs: (p.elapsed_ms as number | undefined) ?? m.elapsedMs,
              runId: (p.run_id as string | undefined) ?? m.runId,
              streaming: undefined,
            }));
            // Persist the final shape — and clear the draft from local
            // storage for any prior "in-flight" snapshot.
            saveMessages(get().messages);
          },
          error: (p) => {
            const errText = (p.error as string) || "stream error";
            patchDraft((m) => ({ ...m, text: `连接失败：${errText}`, streaming: undefined }));
            saveMessages(get().messages);
          },
        },
        { signal: abort.signal },
      );
    } catch (err) {
      // AbortError means a newer send superseded us — don't surface it.
      if ((err as Error)?.name === "AbortError") return;
      // Network or protocol error → fall back to the one-shot POST so a
      // 502/timeout from a misbehaving proxy doesn't kill the chat.
      // Skip the fallback if the route itself 404s (older backend) —
      // that's a real "endpoint missing" failure, not a transient.
      const isMissing = err instanceof ApiError && err.status === 404;
      const isProtocol = err instanceof SseError;
      if (isMissing || isProtocol) {
        patchDraft((m) => ({
          ...m,
          text: `连接失败：${(err as Error).message || "stream error"}`,
          streaming: undefined,
        }));
        saveMessages(get().messages);
      } else {
        fellBack = true;
        try {
          const payload = await apiJson<ConversationResponse>("/api/conversations", {
            method: "POST",
            body: JSON.stringify({
              message: trimmed,
              channel: "web",
              // Same client_id contract as the stream path so history
              // can round-trip stable ids after a one-shot fallback.
              client_id: userMsg.id,
            }),
            signal: abort.signal,
          });
          const res = payload?.result;
          patchDraft((m) => ({
            ...m,
            text: res?.text || "没有返回内容",
            plan: res?.plan,
            toolCalls: res?.tool_calls,
            iterations: res?.iterations,
            elapsedMs: res?.elapsed_ms,
            runId: res?.run_id,
            streaming: undefined,
          }));
          saveMessages(get().messages);
        } catch (fallbackErr) {
          if ((fallbackErr as Error)?.name === "AbortError") return;
          patchDraft((m) => ({
            ...m,
            text: `连接失败：${(fallbackErr as Error).message || "请求失败"}`,
            streaming: undefined,
          }));
          saveMessages(get().messages);
        }
      }
    } finally {
      // Only flip `sending` if this stream is still the active one —
      // a newer send may have taken over already.
      if (activeAbort === abort) {
        activeAbort = null;
        activeAbortDraftId = null;
        set({ sending: false });

        // Queue drain: if this was the in-flight send for the active
        // session and there's a queued message for that session, pop
        // the head and re-enter send().  No abort needed — we're
        // already idle.  Done async without await so the finally
        // block doesn't block on a network call.
        if (!fellBack && get().busyInputMode === "queue") {
          const sid = get().activeSessionId;
          if (sid) {
            const list = get().queueBySession[sid] || [];
            if (list.length > 0) {
              const next = list[0];
              // Drop the head synchronously so the UI updates
              // before the next send() appends a fresh user msg.
              set((s) => {
                const remaining = (s.queueBySession[sid] || []).slice(1);
                const nextMap = { ...s.queueBySession };
                if (remaining.length === 0) delete nextMap[sid];
                else nextMap[sid] = remaining;
                return { queueBySession: nextMap };
              });
              // Fire-and-forget — same flow as the user clicking Send.
              void get().send(next.text);
            }
          }
        }
        if (!fellBack) {
          // After every send the message counter on the active session moves;
          // refresh the session list so the picker badge stays in sync.
          get().loadSessions().catch(() => undefined);
        }
      }
    }
  },
  cancel: () => {
    if (activeAbort) {
      activeAbort.abort();
      const draftId = activeAbortDraftId;
      activeAbort = null;
      activeAbortDraftId = null;
      if (draftId) {
        const cur = get().messages;
        const idx = cur.findIndex((m) => m.id === draftId);
        if (idx >= 0 && cur[idx].streaming) {
          const draft = cur[idx];
          const suffix = draft.text ? "\n\n（已中断）" : "（已中断）";
          const next = cur.slice();
          next[idx] = { ...draft, text: draft.text + suffix, streaming: undefined };
          set({ messages: next });
          saveMessages(next);
        }
      }
    }
    set({ sending: false });
  },
  clear: () => {
    if (activeAbort) {
      activeAbort.abort();
      activeAbort = null;
      activeAbortDraftId = null;
    }
    set({ messages: [], sending: false });
    saveMessages([]);
  },

  // ── Session management ──────────────────────────────────────
  // Backend SessionManager already persists across restarts (Phase B).
  // These actions are just thin wrappers over the existing
  // /api/sessions REST surface, with one piece of glue: switching
  // session also pulls history and rewrites the local message log so
  // the chat view reflects what Commander will see on the next turn.

  loadSessions: async () => {
    set({ sessionsLoading: true });
    try {
      const data = await apiJson<{ sessions: SessionSummary[] }>("/api/sessions");
      const list = data?.sessions || [];
      // Active session id: prefer the explicit `is_active` flag from
      // backend; fall back to /stats so first-load works even before
      // any session has been explicitly activated.
      let activeId = list.find((s) => s.is_active)?.id || null;
      if (!activeId) {
        try {
          const stats = await apiJson<{ active_session: string | null }>(
            "/api/sessions/stats/overview",
          );
          activeId = stats?.active_session || null;
        } catch {
          // ignore — list is still useful
        }
      }
      set({ sessions: list, activeSessionId: activeId });
    } catch {
      set({ sessions: [] });
    } finally {
      set({ sessionsLoading: false });
    }
  },

  switchSession: async (sessionId) => {
    if (!sessionId) return;
    if (get().activeSessionId === sessionId) return;
    try {
      await apiJson(`/api/sessions/${encodeURIComponent(sessionId)}/active`, {
        method: "POST",
      });
      // Pull history and rebuild the local message log.  Backend
      // returns OpenAI-style {role, content, timestamp, ...} rows.
      const history = await apiJson<{ messages: HistoryMessage[] }>(
        `/api/sessions/${encodeURIComponent(sessionId)}/history?limit=200`,
      );
      const rows = (history?.messages || []).filter(
        (m) => m.role === "user" || m.role === "assistant",
      );
      const messages: ChatMessage[] = rows.map((m, i) =>
        makeMessage(m.role as ChatMessage["role"], m.content || "", {
          createdAt: (m.timestamp || Date.now() / 1000) * 1000,
          // Prefer the backend's stable client_id when present. Fall
          // back to a synthetic id only for rows that pre-date it.
          id: m.client_id || `hist-${sessionId}-${i}`,
        }),
      );
      set({ activeSessionId: sessionId, messages });
      saveMessages(messages);
      // refresh badges (is_active flag moves)
      get().loadSessions().catch(() => undefined);
    } catch {
      // leave UI as-is on failure; user sees the error via no state change
    }
  },

  createNewSession: async (name = "") => {
    const data = await apiJson<{ id: string; name: string }>("/api/sessions", {
      method: "POST",
      body: JSON.stringify({ name }),
    });
    if (data?.id) {
      // The backend just made this session active by virtue of
      // SessionManager._active_session_id = session_id in create_session.
      // We switch the UI to match — empty chat, no history yet.
      set({ activeSessionId: data.id, messages: [] });
      saveMessages([]);
      await get().loadSessions();
    }
  },

  deleteSession: async (sessionId) => {
    await apiJson(`/api/sessions/${encodeURIComponent(sessionId)}`, {
      method: "DELETE",
    });
    // If we just deleted the active one, clear local view.
    if (get().activeSessionId === sessionId) {
      set({ activeSessionId: null, messages: [] });
      saveMessages([]);
    }
    await get().loadSessions();
  },

  renameSession: async (sessionId, name) => {
    const trimmed = (name || "").trim();
    if (!trimmed) return;
    // Optimistic update — flip the local cache immediately so the
    // rename feels instant.  Revert + reload if the server rejects.
    const before = get().sessions;
    set({
      sessions: before.map((s) => (s.id === sessionId ? { ...s, name: trimmed } : s)),
    });
    try {
      await apiJson(`/api/sessions/${encodeURIComponent(sessionId)}`, {
        method: "PATCH",
        body: JSON.stringify({ name: trimmed }),
      });
    } catch (err) {
      // Roll back — the server's authoritative; reload to be sure.
      set({ sessions: before });
      await get().loadSessions().catch(() => undefined);
      throw err;
    }
  },

  regenerate: async () => {
    // Re-send the most recent user message.  Trims off any assistant
    // reply that came after it so the user sees a clean one-for-one
    // retry instead of two responses stacked together.
    const messages = get().messages;
    let userIdx = -1;
    for (let i = messages.length - 1; i >= 0; i--) {
      if (messages[i].role === "user") {
        userIdx = i;
        break;
      }
    }
    if (userIdx < 0) return; // nothing to retry

    const userText = messages[userIdx].text;
    // Drop everything from the user message onward — the new send()
    // will append a fresh user + draft pair.  We do NOT drop the user
    // message itself; the fresh send re-adds it.
    const trimmed = messages.slice(0, userIdx);
    set({ messages: trimmed, sending: false });
    saveMessages(trimmed);
    await get().send(userText);
  },

  editUserAndResend: async (messageId, newText) => {
    // Edit a user message and re-send: drop everything from this user
    // message onward (so any trailing assistant reply goes with it),
    // then call send() with the new text.  The send() flow appends a
    // fresh user + draft pair, so the user sees their edited text in
    // the same position with a new response.
    const trimmed = (newText || "").trim();
    if (!trimmed) return;
    const messages = get().messages;
    const idx = messages.findIndex((m) => m.id === messageId);
    if (idx < 0) return;
    const target = messages[idx];
    if (target.role !== "user") return;
    // If nothing changed, this is a no-op (don't waste an LLM call).
    if (target.text === trimmed) return;

    // Drop the old user message and anything after it.  send() will
    // re-add the user message + a fresh draft at the end.
    const next = messages.slice(0, idx);
    set({ messages: next, sending: false });
    saveMessages(next);
    await get().send(trimmed);
  },

  setBusyInputMode: (mode) => {
    saveBusyInputMode(mode);
    set({ busyInputMode: mode });
  },
  removeQueued: (queueId, sessionId) => {
    const sid = sessionId || get().activeSessionId;
    if (!sid) return;
    set((s) => {
      const list = s.queueBySession[sid] || [];
      const next = list.filter((q) => q.id !== queueId);
      const nextMap = { ...s.queueBySession };
      if (next.length === 0) delete nextMap[sid];
      else nextMap[sid] = next;
      return { queueBySession: nextMap };
    });
  },
}));

// Shape of a row from /api/sessions/{id}/history.
type HistoryMessage = {
  role: string;
  content: string;
  timestamp?: number;
  token_count?: number;
  metadata?: Record<string, unknown>;
  // Stable client-side id baked into ``Message.metadata`` server-side.
  client_id?: string | null;
};
