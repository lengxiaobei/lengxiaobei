import { useCallback, useState } from "react";
import {
  AlertTriangle,
  Check,
  Copy,
  ExternalLink,
  FileText,
  Globe2,
  Loader2,
  ShieldCheck,
} from "lucide-react";
import { apiJson } from "../../api/client";
import { useSystemStore } from "../../stores/systemStore";
import { commandLabel, evidencePathLabel, shortPath } from "./evidenceLabels";

export function EvidenceText({ text, tone }: { text: string; tone: "ok" | "warn" }) {
  const Icon = tone === "ok" ? ShieldCheck : AlertTriangle;
  return (
    <div className={`task-evidence-text task-evidence-text-${tone}`} title={text}>
      <Icon size={12} />
      <span>{text}</span>
    </div>
  );
}

export function EvidenceWebQuery({ query }: { query: string }) {
  const [copied, setCopied] = useState(false);
  const isUrl = isHttpUrl(query);
  const label = webQueryLabel(query);
  const copyQuery = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(query);
      setCopied(true);
      setTimeout(() => setCopied(false), 1200);
    } catch {
      // ignore
    }
  }, [query]);

  return (
    <div className="task-evidence-web">
      {isUrl ? (
        <a href={query} target="_blank" rel="noreferrer" title={query}>
          <ExternalLink size={12} />
          <span>{label}</span>
        </a>
      ) : (
        <span className="task-evidence-web-label" title={query}>
          <Globe2 size={12} />
          {label}
        </span>
      )}
      <button
        className="task-evidence-copy"
        onClick={copyQuery}
        title={isUrl ? "复制来源地址" : "复制搜索词"}
        aria-label={isUrl ? "复制来源地址" : "复制搜索词"}
      >
        {copied ? <Check size={12} /> : <Copy size={12} />}
      </button>
    </div>
  );
}

export function EvidenceCommand({ command }: { command: string }) {
  const [copied, setCopied] = useState(false);
  const label = commandLabel(command);
  const copyCommand = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(label);
      setCopied(true);
      setTimeout(() => setCopied(false), 1200);
    } catch {
      // ignore
    }
  }, [label]);

  return (
    <div className="task-evidence-command">
      <span className="task-evidence-command-label" title={label}>{label}</span>
      <button
        className="task-evidence-copy"
        onClick={copyCommand}
        title="复制处理信息"
        aria-label="复制处理信息"
      >
        {copied ? <Check size={12} /> : <Copy size={12} />}
      </button>
    </div>
  );
}

export function EvidenceBrowserAction({ action }: { action: string }) {
  const [copied, setCopied] = useState(false);
  const isUrl = isHttpUrl(action);
  const label = browserActionLabel(action);
  const copyAction = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(action);
      setCopied(true);
      setTimeout(() => setCopied(false), 1200);
    } catch {
      // ignore
    }
  }, [action]);

  return (
    <div className="task-evidence-web">
      {isUrl ? (
        <a href={action} target="_blank" rel="noreferrer" title={action}>
          <ExternalLink size={12} />
          <span>{label}</span>
        </a>
      ) : (
        <span className="task-evidence-web-label" title={action}>
          <Globe2 size={12} />
          {label}
        </span>
      )}
      <button
        className="task-evidence-copy"
        onClick={copyAction}
        title="复制浏览器目标"
        aria-label="复制浏览器目标"
      >
        {copied ? <Check size={12} /> : <Copy size={12} />}
      </button>
    </div>
  );
}

export function EvidencePath({ path, mode = "open" }: { path: string; mode?: "open" | "location" }) {
  const [copied, setCopied] = useState(false);
  const [openState, setOpenState] = useState<"idle" | "opening" | "opened" | "failed">("idle");
  const [openError, setOpenError] = useState("");
  const apiBase = useSystemStore((s) => s.apiBase);
  const label = evidencePathLabel(path);
  const isRemote = isHttpUrl(path);
  const openEnabled = mode === "open";
  const locationLabel = `${isRemote ? "来源" : "位置"} · ${shortPath(path)}`;
  const copyPath = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(path);
      setCopied(true);
      setTimeout(() => setCopied(false), 1200);
    } catch {
      // ignore
    }
  }, [path]);
  const openLocalPath = useCallback(async () => {
    if (isRemote || openState === "opening") return;
    setOpenState("opening");
    setOpenError("");
    try {
      const result = await apiJson<{ ok: boolean; error?: string }>(
        "/api/local-actions/open",
        { method: "POST", body: JSON.stringify({ path }) },
        apiBase,
      );
      if (!result.ok) {
        setOpenState("failed");
        setOpenError(result.error || "系统没有返回具体原因");
        return;
      }
      setOpenState("opened");
      setTimeout(() => setOpenState("idle"), 1600);
    } catch (err) {
      setOpenState("failed");
      setOpenError(err instanceof Error ? err.message : String(err));
    }
  }, [apiBase, isRemote, openState, path]);

  return (
    <div className="task-evidence-path">
      {!openEnabled ? (
        <span className="task-evidence-location" title={path}>
          <FileText size={12} />
          <span>{locationLabel}</span>
        </span>
      ) : isRemote ? (
        <a href={path} target="_blank" rel="noreferrer" title={path}>
          <ExternalLink size={12} />
          <span>{label}</span>
        </a>
      ) : (
        <button
          type="button"
          className={`task-evidence-open task-evidence-open-${openState}`}
          onClick={() => void openLocalPath()}
          disabled={openState === "opening"}
          title={openError || path}
          aria-label={label}
        >
          {openState === "opening" ? <Loader2 size={12} className="spin" /> : <ExternalLink size={12} />}
          <span>
            {openState === "opened" ? "已打开" : openState === "failed" ? "打开失败" : label}
          </span>
        </button>
      )}
      <button
        className="task-evidence-copy"
        onClick={copyPath}
        title="复制路径"
        aria-label="复制路径"
      >
        {copied ? <Check size={12} /> : <Copy size={12} />}
      </button>
    </div>
  );
}

export function EvidenceChangedPath({ path }: { path: string }) {
  const [copied, setCopied] = useState(false);
  const copyPath = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(path);
      setCopied(true);
      setTimeout(() => setCopied(false), 1200);
    } catch {
      // ignore
    }
  }, [path]);

  return (
    <div className="task-evidence-path">
      <span title={path}>
        <FileText size={12} />
        <span>已处理 · {shortPath(path)}</span>
      </span>
      <button
        className="task-evidence-copy"
        onClick={copyPath}
        title="复制路径"
        aria-label="复制路径"
      >
        {copied ? <Check size={12} /> : <Copy size={12} />}
      </button>
    </div>
  );
}

function webQueryLabel(query: string): string {
  if (isHttpUrl(query)) {
    try {
      const url = new URL(query);
      const host = url.hostname.replace(/^www\./, "");
      if (host.includes("theverge.com")) return "The Verge AI";
      if (host.includes("techcrunch.com")) return "TechCrunch AI";
      if (host.includes("artificialintelligence-news.com")) return "AI News";
      if (host.includes("hnrss.org")) return "Hacker News AI";
      return host;
    } catch {
      return "网页来源";
    }
  }
  const compact = query.replace(/\s+/g, " ").trim();
  if (!compact) return "搜索";
  return compact.length > 42 ? `搜索：${compact.slice(0, 42)}...` : `搜索：${compact}`;
}

function browserActionLabel(action: string): string {
  const compact = action.replace(/\s+/g, " ").trim();
  if (!compact) return "浏览器动作";
  if (isHttpUrl(compact)) return webQueryLabel(compact);
  return compact.length > 42 ? `打开/搜索：${compact.slice(0, 42)}...` : `打开/搜索：${compact}`;
}

export function isHttpUrl(value: string): boolean {
  return /^https?:\/\//i.test(value.trim());
}
