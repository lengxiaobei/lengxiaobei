import { useState } from "react";
import {
  AlertTriangle,
  Check,
  ExternalLink,
  FileText,
  Image as ImageIcon,
  Loader2,
  ShieldCheck,
  Terminal,
  X,
} from "lucide-react";
import type { ChatMessage } from "../../stores/chatStore";
import { useSystemStore } from "../../stores/systemStore";
import { EvidenceChangedPath, EvidencePath } from "./EvidenceChips";
import { isImagePath } from "./evidenceLabels";

export type TaskDelivery = {
  tone: "created" | "opened" | "installed" | "removed";
  title: string;
  kind: string;
  headline: string;
  detail: string;
  primaryPath?: string;
  previewPath?: string;
  artifactPath?: string;
  launcherPath?: string;
  changedPaths: string[];
  verified: boolean;
  canOpen: boolean;
  canInstall: boolean;
  canRemove: boolean;
};

export type TaskDeliveryAction = "open" | "install" | "remove" | "verify";

export type TaskDeliveryActionState = {
  action: TaskDeliveryAction;
  status: "running" | "done" | "failed";
  message: string;
} | null;

export function TaskDeliveryCard({
  delivery,
  disabled,
  actionState,
  onAction,
}: {
  delivery: TaskDelivery;
  disabled: boolean;
  actionState: TaskDeliveryActionState;
  onAction: (action: TaskDeliveryAction) => void;
}) {
  const actions = deliveryActions(delivery);
  const openHandledByActionBar = actions.includes("open");
  return (
    <div className={`task-delivery-card task-delivery-${delivery.tone}`}>
      <div className="task-delivery-head">
        <span className="task-delivery-icon">{taskDeliveryIcon(delivery.tone)}</span>
        <div className="task-delivery-title">
          <strong>{delivery.headline}</strong>
          <span>{delivery.title}</span>
        </div>
        {delivery.verified && (
          <span className="task-delivery-pill">
            <ShieldCheck size={12} />
            已检查
          </span>
        )}
      </div>
      <p>{delivery.detail}</p>
      {delivery.previewPath && (
        <LocalImagePreview path={delivery.previewPath} title={`${delivery.title}预览`} />
      )}
      {(delivery.primaryPath || delivery.previewPath || delivery.changedPaths.length > 0) && (
        <div className="task-delivery-actions">
          {delivery.primaryPath && (
            <EvidencePath path={delivery.primaryPath} mode={openHandledByActionBar ? "location" : "open"} />
          )}
          {delivery.previewPath && delivery.previewPath !== delivery.primaryPath && !isImagePath(delivery.previewPath) && (
            <EvidencePath path={delivery.previewPath} mode="location" />
          )}
          {delivery.changedPaths.slice(0, 3).map((path) => (
            <EvidenceChangedPath key={path} path={path} />
          ))}
        </div>
      )}
      {actions.length > 0 && (
        <div className="task-delivery-next-actions">
          {actions.map((action) => (
            <button
              key={action}
              type="button"
              className="trace-link"
              onClick={() => onAction(action)}
              disabled={disabled}
              title={deliveryActionTitle(action)}
            >
              {deliveryActionIcon(action)}
              {deliveryActionLabel(action)}
            </button>
          ))}
        </div>
      )}
      {actionState && (
        <div className={`task-delivery-action-status task-delivery-action-${actionState.status}`}>
          {actionState.status === "running" ? (
            <Loader2 size={12} className="spin" />
          ) : actionState.status === "failed" ? (
            <AlertTriangle size={12} />
          ) : (
            <Check size={12} />
          )}
          <span>{actionState.message}</span>
        </div>
      )}
    </div>
  );
}

export function deliveryActionRunningText(action: TaskDeliveryAction): string {
  const labels: Record<TaskDeliveryAction, string> = {
    open: "正在打开…",
    install: "正在安装桌面入口…",
    remove: "正在删除相关文件…",
    verify: "正在补检查…",
  };
  return labels[action];
}

export function buildTaskDelivery(message: ChatMessage): TaskDelivery | null {
  const taskRunDelivery = buildTaskDeliveryFromRun(message);
  if (taskRunDelivery) return taskRunDelivery;

  const intent = message.plan?.intent;
  const args = message.plan?.args ?? {};
  if (!intent || !isLocalDeliveryIntent(intent)) return buildLegacyTaskDelivery(message);

  const status = message.taskAssessment
    ? normalizeTaskStatus(message.taskAssessment.status || "unknown", message.text)
    : "completed";
  if (!["completed", "completed_unverified"].includes(status)) return null;

  const evidence = message.taskAssessment?.evidence;
  const artifacts = uniqueStrings(evidence?.artifacts ?? []);
  const changedFiles = uniqueStrings(evidence?.files_changed ?? []);
  const verification = uniqueStrings(evidence?.verification ?? []);
  const verified = verification.length > 0 && status === "completed";
  const title = stringArg(args, "title") || "本地产物";
  const kind = stringArg(args, "kind");
  const launcherPath = stringArg(args, "launcher_path")
    || artifacts.find(isDesktopLauncherPathForDelivery)
    || changedFiles.find(isDesktopLauncherPathForDelivery)
    || "";

  if (intent === "local_html_artifact" || intent === "local_markdown_artifact") {
    const path = stringArg(args, "path")
      || artifacts.find((item) => isDeliveryArtifactPath(item))
      || changedFiles.find((item) => isDeliveryArtifactPath(item))
      || "";
    const previewPath = artifacts.find((item) => isImagePath(item) && item !== path);
    const kindLabel = deliveryKindLabel(stringArg(args, "kind"), path);
    const createdTitle = title || titleFromPath(path);
    return {
      tone: "created",
      title: createdTitle,
      kind,
      headline: `${kindLabel}已生成`,
      detail: verified ? "已保存到本机，并做过基础检查。" : "已保存到本机，还需要再做一次检查。",
      primaryPath: path,
      previewPath,
      artifactPath: path,
      launcherPath,
      changedPaths: [],
      verified,
      canOpen: Boolean(path),
      canInstall: isInstallableDelivery(path, kind),
      canRemove: Boolean(path || launcherPath),
    };
  }

  if (intent === "open_recent_artifact") {
    const path = stringArg(args, "target_path") || stringArg(args, "path");
    const label = deliveryKindLabel(stringArg(args, "target_kind"), path);
    return {
      tone: "opened",
      title,
      kind: stringArg(args, "target_kind") || kind,
      headline: `已打开${label}`,
      detail: "如果窗口没有弹到最前面，可以点下面按钮再打开一次。",
      primaryPath: path,
      artifactPath: stringArg(args, "path") || path,
      launcherPath,
      changedPaths: [],
      verified,
      canOpen: Boolean(path),
      canInstall: isInstallableDelivery(stringArg(args, "path") || path, kind),
      canRemove: Boolean(path || launcherPath),
    };
  }

  if (intent === "install_recent_artifact") {
    const launcherPath = stringArg(args, "launcher_path");
    const artifactPath = stringArg(args, "path");
    return {
      tone: "installed",
      title,
      kind,
      headline: "桌面入口已安装",
      detail: "以后可以从桌面入口直接启动这个产物。",
      primaryPath: launcherPath,
      artifactPath,
      launcherPath,
      changedPaths: [],
      verified,
      canOpen: Boolean(launcherPath || artifactPath),
      canInstall: false,
      canRemove: Boolean(launcherPath || artifactPath),
    };
  }

  if (intent === "remove_recent_artifact") {
    const targets = stringArrayArg(args.delete_targets);
    return {
      tone: "removed",
      title,
      kind,
      headline: "已清理本地产物",
      detail: targets.length > 0 ? `已清理 ${targets.length} 项相关文件。` : "相关文件已经清理。",
      changedPaths: targets,
      verified,
      canOpen: false,
      canInstall: false,
      canRemove: false,
    };
  }

  return null;
}

export function buildDeliveryActionPrompt(delivery: TaskDelivery, action: TaskDeliveryAction): string {
  const artifactPath = delivery.artifactPath || delivery.primaryPath || "";
  const launcherPath = delivery.launcherPath || "";
  const lines = [
    deliveryActionObjective(delivery, action),
    "",
    `标题：${delivery.title}`,
    `类型：${delivery.kind || deliveryKindLabel("", artifactPath || launcherPath)}`,
  ];
  if (artifactPath) {
    lines.push(`产物路径：${artifactPath}`);
  }
  if (launcherPath) {
    lines.push(`桌面入口：${launcherPath}`);
  }
  if (action === "open" && delivery.tone === "installed" && launcherPath) {
    lines.push("打开目标：桌面入口");
  }
  lines.push("");
  lines.push("要求：");
  if (action === "verify") {
    lines.push("- 必须实际运行检查命令或文件存在性检查。");
    lines.push("- 只汇报检查结果，不要写长报告。");
  } else {
    lines.push("- 直接执行这个动作。");
    lines.push("- 成功或失败都要给出明确结果。");
  }
  return lines.join("\n");
}

function taskDeliveryIcon(tone: TaskDelivery["tone"]) {
  if (tone === "removed") return <Check size={14} />;
  if (tone === "opened") return <ExternalLink size={14} />;
  if (tone === "installed") return <Terminal size={14} />;
  return <FileText size={14} />;
}

function LocalImagePreview({ path, title }: { path: string; title: string }) {
  const [failed, setFailed] = useState(false);
  const apiBase = useSystemStore((s) => s.apiBase);
  if (!path || failed) return null;
  const params = new URLSearchParams({ path });
  const src = `${apiBase}/api/local-actions/preview?${params.toString()}`;
  return (
    <figure className="task-delivery-preview">
      <img
        src={src}
        alt={title}
        loading="lazy"
        onError={() => setFailed(true)}
      />
      <figcaption>
        <ImageIcon size={12} />
        预览截图
      </figcaption>
    </figure>
  );
}

function deliveryActions(delivery: TaskDelivery): TaskDeliveryAction[] {
  const actions: TaskDeliveryAction[] = [];
  if (delivery.canOpen) actions.push("open");
  if (delivery.canInstall) actions.push("install");
  if (!delivery.verified && delivery.artifactPath) actions.push("verify");
  if (delivery.canRemove) actions.push("remove");
  return actions;
}

function deliveryActionIcon(action: TaskDeliveryAction) {
  if (action === "install") return <Terminal size={12} />;
  if (action === "remove") return <X size={12} />;
  if (action === "verify") return <ShieldCheck size={12} />;
  return <ExternalLink size={12} />;
}

function deliveryActionLabel(action: TaskDeliveryAction): string {
  const labels: Record<TaskDeliveryAction, string> = {
    open: "打开",
    install: "装桌面",
    remove: "删除",
    verify: "补检查",
  };
  return labels[action];
}

function deliveryActionTitle(action: TaskDeliveryAction): string {
  const labels: Record<TaskDeliveryAction, string> = {
    open: "让冷小北打开这个产物",
    install: "给这个产物生成桌面启动入口",
    remove: "删除这个产物及相关桌面入口",
    verify: "补一次文件或项目检查",
  };
  return labels[action];
}

function buildTaskDeliveryFromRun(message: ChatMessage): TaskDelivery | null {
  const run = message.taskRun;
  if (!run || run.kind !== "local_artifact") return null;
  const artifacts = run.artifacts ?? [];
  const primary = artifacts.find((item) =>
    item.kind !== "image" && item.kind !== "launcher" && isDeliveryArtifactPath(item.path)
  ) || artifacts.find((item) => item.kind !== "image") || artifacts[0];
  if (!primary?.path) return null;

  const image = artifacts.find((item) => item.kind === "image" || isImagePath(item.path));
  const launcher = artifacts.find((item) => item.kind === "launcher" || isDesktopLauncherPathForDelivery(item.path));
  const previewPath = primary.preview_path || image?.path || "";
  const verified = run.status === "completed" && run.verification?.status === "passed";
  const kind = deliveryKindFromTaskRunArtifact(primary.kind, primary.path);
  const label = deliveryKindLabel(kind, primary.path);
  const title = titleFromPath(primary.path);
  const detail =
    run.verification?.summary
    || (verified ? "已保存到本机，并做过基础检查。" : "已保存到本机，还需要再做一次检查。");

  return {
    tone: "created",
    title,
    kind,
    headline: `${label}已生成`,
    detail,
    primaryPath: primary.path,
    previewPath,
    artifactPath: primary.path,
    launcherPath: launcher?.path || "",
    changedPaths: [],
    verified,
    canOpen: Boolean(primary.actions?.includes("open") || primary.path),
    canInstall: Boolean(primary.actions?.includes("install") || isInstallableDelivery(primary.path, kind)),
    canRemove: Boolean(primary.actions?.includes("remove") || primary.path || launcher?.path),
  };
}

function deliveryKindFromTaskRunArtifact(kind: string, path: string): string {
  if (kind === "html" || kind === "markdown" || kind === "launcher") return kind;
  if (path.toLowerCase().endsWith(".html") || path.toLowerCase().endsWith(".htm")) return "html";
  if (path.toLowerCase().endsWith(".md") || path.toLowerCase().endsWith(".markdown")) return "markdown";
  return kind || "generic";
}

function buildLegacyTaskDelivery(message: ChatMessage): TaskDelivery | null {
  const text = message.text || "";
  if (!looksLikeLegacyLocalDelivery(text)) return null;
  const paths = extractAbsoluteDeliveryPaths(text);
  const artifactPath = paths.find((path) =>
    isDeliveryArtifactPath(path)
    && !isImagePath(path)
    && !isDesktopLauncherPathForDelivery(path)
  ) || "";
  if (!artifactPath) return null;

  const previewPath = paths.find((path) => isImagePath(path)) || "";
  const launcherPath = paths.find((path) => isDesktopLauncherPathForDelivery(path)) || "";
  const title = legacyDeliveryTitle(artifactPath, text);
  const kind = legacyDeliveryKind(title, artifactPath);
  const verified = legacyDeliveryVerified(text);
  const kindLabel = deliveryKindLabel(kind, artifactPath);
  return {
    tone: "created",
    title,
    kind,
    headline: `${kindLabel}已生成`,
    detail: verified ? "已保存到本机，并做过基础检查。" : "已保存到本机，还需要再做一次检查。",
    primaryPath: artifactPath,
    previewPath,
    artifactPath,
    launcherPath,
    changedPaths: [],
    verified,
    canOpen: true,
    canInstall: isInstallableDelivery(artifactPath, kind),
    canRemove: true,
  };
}

function isLocalDeliveryIntent(intent: string): boolean {
  return intent === "local_html_artifact"
    || intent === "local_markdown_artifact"
    || intent === "open_recent_artifact"
    || intent === "install_recent_artifact"
    || intent === "remove_recent_artifact";
}

function stringArg(args: Record<string, unknown>, key: string): string {
  const value = args[key];
  return typeof value === "string" ? value.trim() : "";
}

function stringArrayArg(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return uniqueStrings(value.map((item) => String(item || "")));
}

function isDeliveryArtifactPath(path: string): boolean {
  const lower = path.toLowerCase();
  return lower.endsWith(".html")
    || lower.endsWith(".htm")
    || lower.endsWith(".md")
    || lower.endsWith(".markdown")
    || isDesktopLauncherPathForDelivery(path);
}

function isDesktopLauncherPathForDelivery(path: string): boolean {
  const lower = path.replace(/\\/g, "/").toLowerCase();
  return lower.endsWith(".command") || lower.endsWith(".app") || lower.includes(".app/");
}

function looksLikeLegacyLocalDelivery(text: string): boolean {
  const compact = text.replace(/\s+/g, "");
  return (
    /(?:\/Users|\/tmp|~\/)[^`"'，。；;\n]+?\.(?:html?|md|markdown)/i.test(text)
    && (
      compact.includes("本地产物做好")
      || compact.includes("已经生成到本机")
      || compact.includes("做好了")
      || compact.includes("写好了")
      || compact.includes("保存位置")
      || compact.includes("验证")
      || compact.includes("文件检查")
    )
  );
}

function extractAbsoluteDeliveryPaths(text: string): string[] {
  const matches = text.matchAll(/(?:\/Users|\/tmp|~\/)[^`"'，。；;\n]+?\.(?:html?|md|markdown|png|jpe?g|webp|gif|command)/gi);
  return uniqueStrings(
    Array.from(matches, (match) =>
      match[0]
        .trim()
        .replace(/[)）\].,，。；;:：]+$/g, ""),
    ),
  );
}

function legacyDeliveryTitle(path: string, text: string): string {
  const locationMatch = text.match(/保存位置[:：]\s*(?:桌面|本机)?[「“"]([^」”"]+)[」”"]/);
  const quotedLocation = cleanLegacyTitleCandidate(locationMatch?.[1]);
  if (quotedLocation) return quotedLocation;
  const plainLocation = cleanLegacyTitleCandidate(
    text.match(/保存位置[:：]\s*(?!\/Users|\/tmp|~\/)([^\n。；;,，]+)/)?.[1],
  );
  if (plainLocation) return plainLocation;
  const madeTitle = cleanLegacyTitleCandidate(
    text.match(/([^\n。；;,，]{2,40}?)(?:已经)?(?:做好了|写好了|生成了)/)?.[1],
  );
  if (madeTitle) return madeTitle;
  return titleFromPath(path);
}

function cleanLegacyTitleCandidate(value: string | undefined): string {
  const candidate = (value || "")
    .trim()
    .replace(/^(?:我已经|已经|这个|一个|本地|桌面)+/, "")
    .replace(/(?:的)?(?:产物|文件|页面|入口)$/, "")
    .trim();
  if (!candidate || candidate.includes("/") || candidate.length > 40) return "";
  return candidate;
}

function legacyDeliveryKind(title: string, path: string): string {
  const compact = `${title} ${path}`.toLowerCase();
  if (compact.includes("贪吃蛇") || compact.includes("snake")) return "snake";
  if (compact.includes("番茄") || compact.includes("pomodoro")) return "timer";
  if (compact.includes("计时") || compact.includes("倒计时") || compact.includes("秒表")) return "timer";
  if (compact.includes("待办") || compact.includes("todo") || compact.includes("checklist")) return "todo";
  if (compact.includes("计算器") || compact.includes("calculator")) return "calculator";
  if (compact.includes("便签") || compact.includes("记事") || compact.includes("note")) return "notes";
  if (path.toLowerCase().endsWith(".md") || path.toLowerCase().endsWith(".markdown")) return "markdown";
  return "generic";
}

function legacyDeliveryVerified(text: string): boolean {
  const compact = text.replace(/\s+/g, "");
  return compact.includes("验证：ok")
    || compact.includes("文件检查：通过")
    || compact.includes("浏览器渲染：通过")
    || compact.includes("浏览器预览：通过")
    || compact.includes("基础检查")
    || compact.includes("验证：通过");
}

function isInstallableDelivery(path: string, kind: string): boolean {
  const lower = path.toLowerCase();
  const lowerKind = kind.toLowerCase();
  if (!path || isDesktopLauncherPathForDelivery(path)) return false;
  return lower.endsWith(".html")
    || lower.endsWith(".htm")
    || ["snake", "timer", "game", "todo", "calculator", "notes"].includes(lowerKind);
}

function deliveryKindLabel(kind: string, path: string): string {
  const lowerKind = kind.toLowerCase();
  const lowerPath = path.toLowerCase();
  if (lowerKind === "launcher" || isDesktopLauncherPathForDelivery(path)) return "桌面入口";
  if (lowerKind === "markdown" || lowerPath.endsWith(".md") || lowerPath.endsWith(".markdown")) return "文档";
  if (lowerKind === "snake") return "小游戏";
  if (lowerKind === "pomodoro" || lowerKind === "timer") return "番茄钟";
  if (lowerKind === "todo") return "待办清单";
  if (lowerKind === "calculator") return "计算器";
  if (lowerKind === "notes") return "便签";
  if (lowerKind === "game") return "小游戏";
  if (lowerPath.endsWith(".html") || lowerPath.endsWith(".htm")) return "本地页面";
  return "本地产物";
}

function titleFromPath(path: string): string {
  const normalized = path.replace(/\\/g, "/");
  const parts = normalized.split("/").filter(Boolean);
  const file = parts[parts.length - 1] || "本地产物";
  if (file === "index.html" && parts.length > 1) return parts[parts.length - 2];
  return file.replace(/\.(html?|md|markdown|command)$/i, "");
}

function deliveryActionObjective(delivery: TaskDelivery, action: TaskDeliveryAction): string {
  if (action === "install") return "把这个本地产物装到桌面。";
  if (action === "remove") return "删除这个本地产物和相关桌面入口。";
  if (action === "verify") return "补一次检查，确认这个本地产物真的可用。";
  if (delivery.tone === "installed" && delivery.launcherPath) return "打开这个桌面入口。";
  return "打开这个本地产物。";
}

function normalizeTaskStatus(status: string, text: string): string {
  const compact = `${status} ${text}`.toLowerCase();
  if (status === "completed") return "completed";
  if (status === "completed_unverified") return "completed_unverified";
  if (status === "incomplete") return "incomplete";
  if (status === "stalled") return "stalled";
  if (status === "blocked") return "blocked";
  if (status === "failed") return "failed";
  if (compact.includes("blocked") || compact.includes("阻塞") || compact.includes("失败")) return "blocked";
  if (compact.includes("unverified") || compact.includes("待检查")) return "completed_unverified";
  return status || "unknown";
}

function uniqueStrings(values: string[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const value of values) {
    const item = String(value || "").trim();
    if (!item || seen.has(item)) continue;
    seen.add(item);
    out.push(item);
  }
  return out;
}
