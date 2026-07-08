export function normalizeTaskStatus(status: string, text: string): string {
  if (
    status === "completed"
    && (
      text.includes("工具调用陷入重复")
      || text.includes("模型未能收敛")
      || text.includes("被标记为 stalled")
      || text.includes("任务被标记为 stalled")
      || text.includes("这轮没有真正动手")
      || text.includes("这轮卡在重复动作上")
      || text.includes("这轮卡在同一个动作上")
      || text.includes("没有把结果综合成最终答案")
    )
  ) {
    return "blocked";
  }
  return status;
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

  if (
    lower.includes("no edit/write file changes")
    || lower.includes("no real source files were changed")
    || lower.includes("produced no edit/write file changes")
  ) {
    return "代码任务没有产生真实源码改动";
  }
  if (lower.includes("skipped_no_changes")) {
    return "未运行检查：没有源码改动可检查";
  }
  if (
    lower.includes("self-report")
    || lower.includes("audit.jsonl")
    || lower.includes("code_snapshot.md")
    || lower.includes("state.json")
  ) {
    return "代码任务只尝试写自我报告，没有形成源码改动";
  }
  if (lower.includes("verification failed") || lower.includes("check failed")) {
    return "自动检查没有通过，还不能确认任务完成";
  }
  if (lower.includes("code_engineer")) {
    if (tone === "check" && (lower.includes("completed") || lower.includes("passed"))) {
      return "代码检查已完成";
    }
    return "代码任务没有跑通";
  }
  if (lower.includes("shell_exec") || lower.includes("shell_readonly")) {
    return "本地命令没有执行成功";
  }
  if (lower.includes("filesystem_")) {
    return "本地文件操作没有成功";
  }
  if (lower.includes("web_search") || lower.includes("web_fetch") || lower.includes("browser_fetch_text")) {
    return "资料检索没有成功";
  }
  if (lower.includes("browser_")) {
    return "浏览器操作没有成功";
  }
  if (lower.includes("tool_call") || lower.includes("tool calls")) {
    return "执行步骤没有跑通";
  }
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
