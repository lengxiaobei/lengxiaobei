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
