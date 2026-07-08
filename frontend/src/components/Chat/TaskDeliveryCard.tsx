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
              className="task-action-link"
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
  return buildTaskDeliveryFromRun(message);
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

export function buildDeliveryActionDisplayText(delivery: TaskDelivery, action: TaskDeliveryAction): string {
  const target = delivery.title || titleFromPath(delivery.artifactPath || delivery.primaryPath || delivery.launcherPath || "");
  if (action === "install") return `装到桌面：${shortDeliveryTarget(target)}`;
  if (action === "remove") return `删除本地产物：${shortDeliveryTarget(target)}`;
  if (action === "verify") return `补检查：${shortDeliveryTarget(target)}`;
  if (delivery.tone === "installed" && delivery.launcherPath) {
    return `打开桌面入口：${shortDeliveryTarget(target)}`;
  }
  return `打开本地产物：${shortDeliveryTarget(target)}`;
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
  const title = titleFromPath(primary.path);
  const actionIds = taskRunActionIds(run.next_actions);
  const tone = taskDeliveryTone(run.presentation?.delivery_tone);

  return {
    tone,
    title,
    kind,
    headline: taskDeliveryHeadline(run),
    detail: taskDeliveryDetail(run),
    primaryPath: primary.path,
    previewPath,
    artifactPath: primary.path,
    launcherPath: launcher?.path || "",
    changedPaths: [],
    verified,
    canOpen: actionIds.has("open"),
    canInstall: actionIds.has("install"),
    canRemove: actionIds.has("remove"),
  };
}

function taskDeliveryTone(value: string | undefined): TaskDelivery["tone"] {
  if (value === "opened" || value === "installed" || value === "removed") return value;
  return "created";
}

function taskRunActionIds(actions: Array<Record<string, string>> | undefined): Set<string> {
  return new Set((actions ?? []).map((action) => String(action.id || "").trim()).filter(Boolean));
}

function taskDeliveryHeadline(run: NonNullable<ChatMessage["taskRun"]>): string {
  return run.presentation?.headline || "本地产物已记录";
}

function taskDeliveryDetail(run: NonNullable<ChatMessage["taskRun"]>): string {
  return run.presentation?.detail || "结果已记录在当前会话。";
}

function deliveryKindFromTaskRunArtifact(kind: string, path: string): string {
  if (kind === "html" || kind === "markdown" || kind === "launcher") return kind;
  if (path.toLowerCase().endsWith(".html") || path.toLowerCase().endsWith(".htm")) return "html";
  if (path.toLowerCase().endsWith(".md") || path.toLowerCase().endsWith(".markdown")) return "markdown";
  return kind || "generic";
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

function shortDeliveryTarget(value: string): string {
  const text = String(value || "本地产物").trim() || "本地产物";
  return text.length > 42 ? `${text.slice(0, 41)}...` : text;
}

function deliveryActionObjective(delivery: TaskDelivery, action: TaskDeliveryAction): string {
  if (action === "install") return "把这个本地产物装到桌面。";
  if (action === "remove") return "删除这个本地产物和相关桌面入口。";
  if (action === "verify") return "补一次检查，确认这个本地产物真的可用。";
  if (delivery.tone === "installed" && delivery.launcherPath) return "打开这个桌面入口。";
  return "打开这个本地产物。";
}
