export function normalizeTaskStatus(status: string): string {
  const value = String(status || "").trim();
  if (value === "stalled") return "blocked";
  if (value === "incomplete") return "failed";
  return value;
}

export function uniqueStrings(items: Array<string | null | undefined>): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of items) {
    const value = String(item || "").trim();
    if (!value || seen.has(value)) continue;
    seen.add(value);
    out.push(value);
  }
  return out;
}

export function humanTaskEvidenceText(
  value: string | null | undefined,
  tone: "check" | "failure" = "failure",
): string {
  const text = String(value || "").trim();
  const lower = text.toLowerCase();
  if (!text) return tone === "check" ? "检查没有返回结果。" : "没有拿到可用结果。";

  if (lower.includes("timeout") || lower.includes("timed out")) {
    return "等待时间太长，结果没有返回。";
  }
  if (lower.includes("permission") || lower.includes("forbidden") || lower.includes("unauthorized")) {
    return "权限不足，动作没有执行成功。";
  }
  if (lower.includes("not found") || lower.includes("404")) {
    return "目标内容没有找到。";
  }
  if (/^\/Users\//.test(text) || text.includes("\\n") || text.includes("{") || text.length > 90) {
    return tone === "check" ? "检查细节已记录。" : "这一步没有产出可用结果，细节已记录。";
  }
  return text;
}

export function humanTaskEvidenceList(
  items: Array<string | null | undefined>,
  tone: "check" | "failure" = "failure",
): string[] {
  return uniqueStrings(items.map((item) => humanTaskEvidenceText(item, tone)));
}
