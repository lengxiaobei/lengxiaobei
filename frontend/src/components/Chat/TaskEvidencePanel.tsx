import { AlertTriangle, ChevronDown, ChevronUp, FileText, Globe2, Image as ImageIcon, ListChecks, ShieldCheck, Terminal } from "lucide-react";
import { useState } from "react";
import type { ChatMessage } from "../../stores/chatStore";
import { isImagePath } from "./evidenceLabels";
import {
  EvidenceBrowserAction,
  EvidenceChangedPath,
  EvidenceCommand,
  EvidencePath,
  EvidenceText,
  EvidenceWebQuery,
} from "./EvidenceChips";
import { uniqueStrings } from "./taskResultUtils";

export function TaskEvidencePanel({
  assessment,
  intent,
}: {
  assessment: NonNullable<ChatMessage["taskAssessment"]>;
  intent?: string;
}) {
  const [detailsOpen, setDetailsOpen] = useState(false);
  const evidence = assessment.evidence;
  const isCodeTask = intent === "code_engineer_task" || intent === "split_small_task";
  const artifacts = uniqueStrings(evidence?.artifacts ?? []);
  const images = artifacts.filter(isImagePath);
  const files = isCodeTask ? [] : artifacts.filter((path) => !isImagePath(path));
  const changedFiles = uniqueStrings([
    ...(evidence?.files_changed ?? []),
    ...(isCodeTask ? artifacts.filter((path) => !isImagePath(path)) : []),
  ]).filter((path) => !files.includes(path));
  const readFiles = uniqueStrings(evidence?.files_read ?? [])
    .filter((path) => !artifacts.includes(path));
  const commands = uniqueStrings(evidence?.commands_run ?? []);
  const webQueries = uniqueStrings(evidence?.web_queries ?? []);
  const verificationCount = evidence?.verification?.length ?? 0;
  const failures = uniqueStrings(evidence?.failures ?? []);
  const publicFailures = failures.map(publicEvidenceLine);
  const browserActions = uniqueStrings(evidence?.browser_actions ?? []);
  const verification = uniqueStrings(evidence?.verification ?? []);
  const publicVerification = verification.map(publicEvidenceLine);
  const primaryCount = files.length + images.length + changedFiles.length;
  const detailCount = readFiles.length + commands.length + webQueries.length
    + browserActions.length + verification.length + failures.length;

  if (
    !artifacts.length
    && !changedFiles.length
    && !readFiles.length
    && !commands.length
    && !webQueries.length
    && !verificationCount
    && !failures.length
    && !browserActions.length
  ) {
    return null;
  }

  return (
    <div className="task-evidence-panel" aria-label="任务证据">
      {primaryCount > 0 && (
        <div className="task-evidence-primary">
          {files.length > 0 && (
            <div className="task-evidence-group">
              <div className="task-evidence-title">
                <FileText size={13} />
                交付物
              </div>
              <div className="task-evidence-list">
                {files.slice(0, 3).map((path) => (
                  <EvidencePath key={path} path={path} />
                ))}
              </div>
            </div>
          )}
          {changedFiles.length > 0 && (
            <div className="task-evidence-group">
              <div className="task-evidence-title">
                <FileText size={13} />
                已处理
              </div>
              <div className="task-evidence-list">
                {changedFiles.slice(0, 3).map((path) => (
                  <EvidenceChangedPath key={path} path={path} />
                ))}
              </div>
            </div>
          )}
          {images.length > 0 && (
            <div className="task-evidence-group">
              <div className="task-evidence-title">
                <ImageIcon size={13} />
                预览
              </div>
              <div className="task-evidence-list">
                {images.slice(0, 2).map((path) => (
                  <EvidencePath key={path} path={path} />
                ))}
              </div>
            </div>
          )}
        </div>
      )}
      {(verificationCount > 0 || failures.length > 0) && (
        <div className="task-evidence-checks">
          {verificationCount > 0 && (
            <span className="task-evidence-pill ok">
              <ShieldCheck size={12} />
              已检查
            </span>
          )}
          {failures.length > 0 && (
            <span className="task-evidence-pill warn" title={publicFailures.join("\n")}>
              <AlertTriangle size={12} />
              有问题
            </span>
          )}
        </div>
      )}
      {detailCount > 0 && (
        <button
          type="button"
          className="task-evidence-details-toggle"
          onClick={() => setDetailsOpen((value) => !value)}
          aria-expanded={detailsOpen}
        >
          {detailsOpen ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
          查看处理记录
          <span>{detailCount} 项</span>
        </button>
      )}
      {detailsOpen && (
        <div className="task-evidence-details">
          {readFiles.length > 0 && (
            <div className="task-evidence-group">
              <div className="task-evidence-title">
                <FileText size={13} />
                读过
              </div>
              <div className="task-evidence-list">
                {readFiles.slice(0, 3).map((path) => (
                  <EvidencePath key={path} path={path} />
                ))}
              </div>
            </div>
          )}
          {commands.length > 0 && (
            <div className="task-evidence-group">
              <div className="task-evidence-title">
                <Terminal size={13} />
                运行过
              </div>
              <div className="task-evidence-list">
                {commands.slice(0, 3).map((command) => (
                  <EvidenceCommand key={command} command={command} />
                ))}
              </div>
            </div>
          )}
          {webQueries.length > 0 && (
            <div className="task-evidence-group">
              <div className="task-evidence-title">
                <Globe2 size={13} />
                查到
              </div>
              <div className="task-evidence-list">
                {webQueries.slice(0, 4).map((query) => (
                  <EvidenceWebQuery key={query} query={query} />
                ))}
              </div>
            </div>
          )}
          {browserActions.length > 0 && (
            <div className="task-evidence-group">
              <div className="task-evidence-title">
                <Globe2 size={13} />
                浏览器
              </div>
              <div className="task-evidence-list">
                {browserActions.slice(0, 3).map((action) => (
                  <EvidenceBrowserAction key={action} action={action} />
                ))}
              </div>
            </div>
          )}
          {verification.length > 0 && (
            <div className="task-evidence-group">
              <div className="task-evidence-title">
                <ListChecks size={13} />
                检查
              </div>
              <div className="task-evidence-list">
                {publicVerification.slice(0, 4).map((item, index) => (
                  <EvidenceText key={`${item}-${index}`} text={item} tone="ok" />
                ))}
              </div>
            </div>
          )}
          {failures.length > 0 && (
            <div className="task-evidence-group">
              <div className="task-evidence-title">
                <AlertTriangle size={13} />
                问题
              </div>
              <div className="task-evidence-list">
                {publicFailures.slice(0, 4).map((item, index) => (
                  <EvidenceText key={`${item}-${index}`} text={item} tone="warn" />
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function publicEvidenceLine(value: string): string {
  const text = String(value || "").trim();
  const lower = text.toLowerCase();
  if (!text) return "没有拿到可用结果。";
  if (lower.includes("timeout") || lower.includes("timed out")) return "等待时间太长，结果没有返回。";
  if (lower.includes("connection") || lower.includes("network") || lower.includes("fetch")) return "连接本地服务时中断。";
  if (lower.includes("permission") || lower.includes("forbidden") || lower.includes("unauthorized")) return "权限不足，动作没有执行成功。";
  if (lower.includes("not found") || lower.includes("404")) return "目标内容没有找到。";
  if (lower.includes("api") || lower.includes("json") || lower.includes("traceback") || lower.includes("tool")) {
    return "执行时遇到内部错误，细节已记录。";
  }
  if (/^\/Users\//.test(text) || text.includes("\\n") || text.length > 90) {
    return "这一步没有产出可用结果，细节已记录。";
  }
  return text;
}

export function taskEvidenceSummary(assessment: NonNullable<ChatMessage["taskAssessment"]>): string {
  const evidence = assessment.evidence;
  const parts = [
    evidence?.files_read?.length ? `${evidence.files_read.length} 个文件` : "",
    evidence?.commands_run?.length ? `${evidence.commands_run.length} 条命令` : "",
    evidence?.web_queries?.length ? `${evidence.web_queries.length} 个来源` : "",
    evidence?.browser_actions?.length ? `${evidence.browser_actions.length} 次浏览器动作` : "",
    evidence?.artifacts?.length ? `${evidence.artifacts.length} 个产物` : "",
    evidence?.verification?.length ? `${evidence.verification.length} 项检查` : "",
    evidence?.failures?.length ? `${evidence.failures.length} 个问题` : "",
  ];
  return parts.filter(Boolean).join(" · ");
}

export function shouldShowEvidencePanel(assessment?: ChatMessage["taskAssessment"]): boolean {
  const evidence = assessment?.evidence;
  if (!evidence) return false;
  return Boolean(
    evidence.files_read?.length
    || evidence.artifacts?.length
    || evidence.commands_run?.length
    || evidence.web_queries?.length
    || evidence.verification?.length
    || evidence.failures?.length
    || evidence.browser_actions?.length,
  );
}

export function taskAssessmentHasFailures(assessment?: ChatMessage["taskAssessment"]): boolean {
  return Boolean(assessment?.evidence?.failures?.length);
}
