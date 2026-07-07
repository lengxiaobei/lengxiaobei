export function compactCommand(command: string): string {
  return String(command || "").replace(/\s+/g, " ").trim();
}

export function commandLabel(command: string): string {
  const compact = compactCommand(command);
  const lower = compact.toLowerCase();
  if (!compact) return "运行本地步骤";

  if (compact === "npm run check") return "前端/构建检查";
  if (lower.includes("pytest backend/tests")) return "后端测试";
  if (lower.startsWith("python3 - <<") && lower.includes("html")) return "验证本地产物文件";
  if (lower.startsWith("python3 - <<")) return "运行本地验证脚本";
  if (lower.startsWith("open ") && (lower.includes(".command") || lower.includes(".app"))) return "启动桌面入口";
  if (lower.startsWith("open ")) return "打开本地产物";
  if (lower.startsWith("curl ") || lower.includes("bing.com") || lower.includes("techcrunch.com")) {
    return "获取网页内容";
  }
  if (lower.startsWith("rg ") || lower.includes(" rg ")) return "搜索代码";
  if (lower.startsWith("git diff")) return "检查代码差异";
  if (lower.startsWith("git status")) return "查看工作区状态";

  return "运行本地步骤";
}

export function evidencePathLabel(path: string): string {
  const normalized = String(path || "").replace(/\\/g, "/");
  const lower = normalized.toLowerCase();
  if (lower.endsWith("/index.html")) return "打开本地页面";
  if (lower.endsWith(".md") || lower.endsWith(".markdown")) return "打开文档";
  if (isImagePath(path) && lower.endsWith("/preview.png")) return "查看预览截图";
  if (isImagePath(path)) return "查看图片";
  if (isDesktopLauncherPath(path)) return "启动桌面入口";
  return `打开文件 · ${shortPath(path)}`;
}

export function isDesktopLauncherPath(path: string): boolean {
  const lower = String(path || "").replace(/\\/g, "/").toLowerCase();
  return lower.endsWith(".command") || lower.endsWith(".app") || lower.includes(".app/");
}

export function isImagePath(path: string): boolean {
  return /\.(png|jpe?g|webp|gif)$/i.test(path);
}

export function shortPath(path: string): string {
  const normalized = String(path || "").replace(/\\/g, "/");
  const parts = normalized.split("/").filter(Boolean);
  if (parts.length <= 4) return path;
  return `.../${parts.slice(-3).join("/")}`;
}
