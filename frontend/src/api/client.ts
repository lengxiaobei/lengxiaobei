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
