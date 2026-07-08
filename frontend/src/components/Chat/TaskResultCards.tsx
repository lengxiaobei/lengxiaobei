import { useState } from "react";
import { AlertTriangle, Brain, ChevronDown, ChevronUp, FileText, Globe2, ListChecks, ShieldCheck } from "lucide-react";
import type { ChatMessage } from "../../stores/chatStore";
import {
  EvidenceBrowserAction,
  EvidenceChangedPath,
  EvidenceCommand,
  EvidencePath,
  EvidenceText,
  EvidenceWebQuery,
  isHttpUrl,
} from "./EvidenceChips";
import { humanTaskEvidenceList, normalizeTaskStatus, uniqueStrings } from "./taskResultUtils";

export type TaskResearch = {
  tone: "research" | "browser";
  headline: string;
  detail: string;
  target: string;
  sources: string[];
  browserActions: string[];
  verified: boolean;
};

export type TaskCodeChange = {
  tone: "ok" | "warn" | "error";
  headline: string;
  detail: string;
  files: string[];
  checks: string[];
  failures: string[];
};

export type TaskWork = {
  tone: "ok" | "warn" | "error";
  headline: string;
  detail: string;
  filesRead: string[];
  filesChanged: string[];
  commands: string[];
  webQueries: string[];
  browserActions: string[];
  checks: string[];
  failures: string[];
};

export function TaskCodeChangeCard({ change }: { change: TaskCodeChange }) {
  return (
    <div className={`task-code-card task-code-${change.tone}`}>
      <div className="task-code-head">
        <span className="task-code-icon">
          {change.tone === "error" ? <AlertTriangle size={14} /> : <FileText size={14} />}
        </span>
        <div className="task-code-title">
          <strong>{change.headline}</strong>
          <span>{change.detail}</span>
        </div>
        {change.checks.length > 0 && (
          <span className="task-delivery-pill">
            <ShieldCheck size={12} />
            已检查
          </span>
        )}
      </div>
      {(change.files.length > 0 || change.checks.length > 0 || change.failures.length > 0) && (
        <div className="task-code-actions">
          {change.files.slice(0, 5).map((path) => (
            <EvidenceChangedPath key={path} path={path} />
          ))}
          {change.checks.slice(0, 3).map((item) => (
            <EvidenceText key={item} text={item} tone="ok" />
          ))}
          {change.failures.slice(0, 3).map((item) => (
            <EvidenceText key={item} text={item} tone="warn" />
          ))}
        </div>
      )}
    </div>
  );
}

export function buildTaskCodeChange(message: ChatMessage): TaskCodeChange | null {
  const run = message.taskRun;
  if (!run || run.kind !== "code_work") return null;
  const evidence = run.evidence || {};

  const status = normalizeTaskStatus(run.status || "unknown", "");
  const files = uniqueStrings([
    ...(evidence.files_changed ?? []),
    ...(evidence.artifacts ?? []),
    ...((run.artifacts ?? []).map((item) => item.path)),
  ]);
  const checks = humanTaskEvidenceList([
    ...(evidence.verification ?? []),
    ...(run.verification?.checks ?? []),
  ], "check");
  const failures = humanTaskEvidenceList([
    ...(evidence.failures ?? []),
    ...(run.failure?.evidence ?? []),
    ...(run.failure?.summary ? [run.failure.summary] : []),
  ]);
  if (!files.length && !checks.length && !failures.length) return null;

  const tone: TaskCodeChange["tone"] =
    taskPresentationTone(run)
    || (status === "completed" ? "ok"
      : status === "completed_unverified" || status === "incomplete" ? "warn"
      : "error");
  return {
    tone,
    headline: taskPresentationHeadline(run, "代码任务结果已记录"),
    detail: taskPresentationDetail(run, failures[0] || "查看文件和检查记录。"),
    files,
    checks,
    failures,
  };
}

export function TaskResearchCard({ research }: { research: TaskResearch }) {
  const [sourcesOpen, setSourcesOpen] = useState(false);
  const sourceCount = research.sources.length + research.browserActions.length;

  return (
    <div className={`task-research-card task-research-${research.tone}`}>
      <div className="task-research-head">
        <span className="task-research-icon">
          {research.tone === "browser" ? <Globe2 size={14} /> : <ListChecks size={14} />}
        </span>
        <div className="task-research-title">
          <strong>{research.headline}</strong>
          <span>{research.target}</span>
        </div>
        {research.verified && (
          <span className="task-delivery-pill">
            <ShieldCheck size={12} />
            已查阅
          </span>
        )}
      </div>
      <p>{research.detail}</p>
      {sourceCount > 0 && (
        <button
          type="button"
          className="task-evidence-details-toggle"
          onClick={() => setSourcesOpen((value) => !value)}
          aria-expanded={sourcesOpen}
        >
          {sourcesOpen ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
          查看检索记录
          <span>{sourceCount} 项</span>
        </button>
      )}
      {sourcesOpen && sourceCount > 0 && (
        <div className="task-research-actions">
          {research.browserActions.slice(0, 2).map((action) => (
            <EvidenceBrowserAction key={`browser-${action}`} action={action} />
          ))}
          {research.sources.slice(0, 4).map((source) => (
            <EvidenceWebQuery key={`source-${source}`} query={source} />
          ))}
        </div>
      )}
    </div>
  );
}

export function buildTaskResearch(message: ChatMessage): TaskResearch | null {
  const run = message.taskRun;
  if (!run || run.kind !== "research") return null;

  const status = normalizeTaskStatus(run.status || "unknown", "");
  if (!["completed", "completed_unverified"].includes(status)) return null;

  const evidence = run.evidence || {};
  const webQueries = uniqueStrings(evidence?.web_queries ?? []);
  const browserActions = uniqueStrings(evidence?.browser_actions ?? []);
  const sources = uniqueStrings(webQueries.filter(isHttpUrl));
  const searchTerms = webQueries.filter((item) => !isHttpUrl(item));
  const verified = Boolean(
    run.verification?.checks?.length
    || run.verification?.status === "passed"
    || sources.length
    || browserActions.length,
  );

  const target = run.objective || browserActions[0] || searchTerms[0] || "资料搜索";
  const isBrowserWork = browserActions.length > 0;
  return {
    tone: isBrowserWork ? "browser" : "research",
    headline: taskPresentationHeadline(run, "资料结果已记录"),
    detail: taskPresentationDetail(run, "正文里是这轮整理出的结果。"),
    target,
    sources: sources.length ? sources : webQueries,
    browserActions,
    verified,
  };
}

export function TaskWorkCard({ work }: { work: TaskWork }) {
  return (
    <div className={`task-work-card task-work-${work.tone}`}>
      <div className="task-work-head">
        <span className="task-work-icon">
          {work.tone === "error" ? <AlertTriangle size={14} /> : <Brain size={14} />}
        </span>
        <div className="task-work-title">
          <strong>{work.headline}</strong>
          <span>{work.detail}</span>
        </div>
        {work.checks.length > 0 && (
          <span className="task-delivery-pill">
            <ShieldCheck size={12} />
            已检查
          </span>
        )}
      </div>
      <div className="task-work-actions">
        {work.filesChanged.slice(0, 4).map((path) => (
          <EvidenceChangedPath key={`changed-${path}`} path={path} />
        ))}
        {work.filesRead.slice(0, 3).map((path) => (
          <EvidencePath key={`read-${path}`} path={path} />
        ))}
        {work.commands.slice(0, 3).map((command) => (
          <EvidenceCommand key={`cmd-${command}`} command={command} />
        ))}
        {work.browserActions.slice(0, 2).map((action) => (
          <EvidenceBrowserAction key={`browser-${action}`} action={action} />
        ))}
        {work.webQueries.slice(0, 3).map((query) => (
          <EvidenceWebQuery key={`query-${query}`} query={query} />
        ))}
        {work.checks.slice(0, 3).map((item) => (
          <EvidenceText key={`check-${item}`} text={item} tone="ok" />
        ))}
        {work.failures.slice(0, 3).map((item) => (
          <EvidenceText key={`failure-${item}`} text={item} tone="warn" />
        ))}
      </div>
    </div>
  );
}

export function buildTaskWork(message: ChatMessage): TaskWork | null {
  return buildTaskWorkFromRun(message);
}

function buildTaskWorkFromRun(message: ChatMessage): TaskWork | null {
  const run = message.taskRun;
  if (!run || run.kind === "local_artifact" || run.kind === "chat" || run.status === "answered") return null;

  const evidence = run.evidence || {};
  const filesRead = uniqueStrings(evidence.files_read ?? []);
  const filesChanged = uniqueStrings([
    ...(evidence.files_changed ?? []),
    ...(evidence.artifacts ?? []),
    ...((run.artifacts ?? []).map((item) => item.path)),
  ]);
  const commands = uniqueStrings(evidence.commands_run ?? []);
  const webQueries = uniqueStrings(evidence.web_queries ?? []);
  const browserActions = uniqueStrings(evidence.browser_actions ?? []);
  const checks = humanTaskEvidenceList([
    ...(evidence.verification ?? []),
    ...(run.verification?.checks ?? []),
  ], "check");
  const failures = humanTaskEvidenceList([
    ...(evidence.failures ?? []),
    ...(run.failure?.evidence ?? []),
    ...(run.failure?.summary ? [run.failure.summary] : []),
  ]);
  const actionLabels = uniqueStrings(
    (run.actions ?? [])
      .map((item) => typeof item.label === "string" ? item.label : "")
      .filter(Boolean),
  );
  const didAnything = filesRead.length
    || filesChanged.length
    || commands.length
    || webQueries.length
    || browserActions.length
    || checks.length
    || failures.length
    || actionLabels.length;
  if (!didAnything) return null;

  const status = normalizeTaskStatus(run.status || "unknown", "");
  const tone: TaskWork["tone"] =
    taskPresentationTone(run)
    || (status === "completed" || status === "answered" ? "ok"
      : status === "blocked" || status === "stalled" || status === "failed" ? "error"
      : "warn");

  return {
    tone,
    headline: taskPresentationHeadline(run, "任务结果已记录"),
    detail: taskPresentationDetail(run, "结果已记录在当前会话。"),
    filesRead,
    filesChanged,
    commands,
    webQueries,
    browserActions,
    checks,
    failures,
  };
}

function taskPresentationHeadline(run: NonNullable<ChatMessage["taskRun"]>, fallback: string): string {
  return run.presentation?.headline || fallback;
}

function taskPresentationDetail(run: NonNullable<ChatMessage["taskRun"]>, fallback: string): string {
  return run.presentation?.detail || fallback;
}

function taskPresentationTone(run: NonNullable<ChatMessage["taskRun"]>): TaskCodeChange["tone"] | null {
  const tone = run.presentation?.tone;
  return tone === "ok" || tone === "warn" || tone === "error" ? tone : null;
}
