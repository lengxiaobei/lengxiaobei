export const DEFAULT_API_BASE = import.meta.env.VITE_API_BASE || "";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public body: string = "",
  ) {
    super(message);
    this.name = "ApiError";
  }
}

function apiUrl(path: string, apiBase = DEFAULT_API_BASE): string {
  if (/^https?:\/\//i.test(path)) return path;
  return `${apiBase}${path}`;
}

function failureMessage(payload: unknown): string | null {
  if (!payload || typeof payload !== "object") return null;
  const body = payload as Record<string, unknown>;
  const status = String(body.status || "").toLowerCase();
  if (
    body.ok === false ||
    ["error", "failed", "failure", "not_found", "unavailable"].includes(status) ||
    (typeof body.error === "string" && body.error.trim().length > 0)
  ) {
    const message = body.detail || body.error || body.message || body.reason;
    return typeof message === "string" && message.trim() ? message : "API returned a failed result";
  }
  return null;
}

export async function apiJson<T>(path: string, init?: RequestInit, apiBase = DEFAULT_API_BASE): Promise<T> {
  const res = await fetch(apiUrl(path, apiBase), {
    ...init,
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
      ...(init?.headers || {}),
    },
  });
  const raw = await res.text();
  if (!res.ok) {
    let message = `API ${res.status}`;
    try {
      const payload = JSON.parse(raw);
      message = payload?.detail || payload?.error || payload?.message || message;
    } catch {}
    throw new ApiError(res.status, message, raw);
  }
  if (!raw.trim()) {
    throw new ApiError(res.status, "API returned an empty response", raw);
  }
  const payload = JSON.parse(raw) as T;
  const businessError = failureMessage(payload);
  if (businessError) {
    throw new ApiError(res.status, businessError, raw);
  }
  return payload;
}

// ── SSE streaming client ─────────────────────────────────────────
//
// POST a JSON body, get back `text/event-stream` from the server.
// `events` is the typed dispatcher; the helper handles the
// byte-stream → SSE-frame parsing so callers can stay in JSON-land.
//
// Behaviour matches the SSE spec closely enough for backend use:
//   * `: ...` lines are comments (used for backend heartbeats) — dropped
//   * Multiple `data:` lines are joined with `\n` per the spec
//   * Frames are split on blank lines; partial frames buffer across reads
//   * `event: <name>` is required to dispatch; otherwise the frame is dropped
//   * `data:` payload is parsed as JSON; if it fails we still dispatch with `null`

export type SseCallbacks = {
  start?: (payload: Record<string, unknown>) => void;
  iter?: (payload: Record<string, unknown>) => void;
  step?: (payload: Record<string, unknown>) => void;
  text?: (payload: Record<string, unknown>) => void;
  done?: (payload: Record<string, unknown>) => void;
  error?: (payload: Record<string, unknown>) => void;
  [eventName: string]: ((payload: Record<string, unknown>) => void) | undefined;
};

export class SseError extends Error {
  constructor(message: string, public eventName?: string) {
    super(message);
    this.name = "SseError";
  }
}

export async function streamSse(
  path: string,
  body: unknown,
  callbacks: SseCallbacks,
  opts: { signal?: AbortSignal; apiBase?: string } = {},
): Promise<void> {
  const res = await fetch(apiUrl(path, opts.apiBase), {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    },
    body: JSON.stringify(body),
    signal: opts.signal,
  });
  if (!res.ok) {
    const raw = await res.text();
    let message = `API ${res.status}`;
    try {
      const payload = JSON.parse(raw);
      message = payload?.detail || payload?.error || payload?.message || message;
    } catch {
      // keep status
    }
    throw new ApiError(res.status, message, raw);
  }
  if (!res.body) {
    throw new SseError("SSE response has no body");
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  let sawDone = false;

  const dispatch = (eventName: string, dataText: string) => {
    let payload: Record<string, unknown> = {};
    if (dataText) {
      try {
        const parsed = JSON.parse(dataText);
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
          payload = parsed as Record<string, unknown>;
        } else {
          payload = { value: parsed };
        }
      } catch {
        payload = { raw: dataText };
      }
    }
    const handler = callbacks[eventName];
    if (handler) handler(payload);
    if (eventName === "done") sawDone = true;
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      // Split into lines; SSE frames are separated by blank lines.
      let frameEnd: number;
      // eslint-disable-next-line no-cond-assign
      while ((frameEnd = buffer.indexOf("\n\n")) !== -1) {
        const rawFrame = buffer.slice(0, frameEnd);
        buffer = buffer.slice(frameEnd + 2);
        let eventName: string | null = null;
        const dataLines: string[] = [];
        for (const line of rawFrame.split("\n")) {
          if (!line || line.startsWith(":")) continue;
          const sep = line.indexOf(":");
          const field = (sep === -1 ? line : line.slice(0, sep)).trim();
          let value = sep === -1 ? "" : line.slice(sep + 1);
          if (value.startsWith(" ")) value = value.slice(1);
          if (field === "event") eventName = value;
          else if (field === "data") dataLines.push(value);
        }
        if (eventName) {
          dispatch(eventName, dataLines.join("\n"));
          if (sawDone) return;
        }
      }
    }
  } finally {
    try {
      reader.releaseLock();
    } catch {
      // ignore
    }
  }

  // Stream ended without a `done` event.  The server either crashed,
  // the proxy (nginx / vite dev) closed the socket, or the network
  // dropped mid-flight.  Whatever the cause, the caller's contract is
  // violated — the consumer is left holding a partial draft and no
  // final answer.  Surface as an SseError so chatStore's error handler
  // can finalise the draft (append "(连接中断)") instead of pretending
  // everything is fine.
  if (!sawDone) {
    throw new SseError("stream truncated: no done event before connection closed");
  }
}
