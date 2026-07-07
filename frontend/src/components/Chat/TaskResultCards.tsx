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
import { normalizeTaskStatus, uniqueStrings } from "./taskResultUtils";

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
  const intent = message.plan?.intent;
  const isSplitSmall = intent === "split_small_task";
  if (intent !== "code_engineer_task" && !isSplitSmall) return null;
  const evidence = message.taskAssessment?.evidence;
  if (!evidence) return null;

  const status = normalizeTaskStatus(message.taskAssessment?.status || "unknown", message.text);
  const files = uniqueStrings([
    ...(evidence.files_changed ?? []),
    ...(evidence.artifacts ?? []),
  ]);
  const checks = uniqueStrings(evidence.verification ?? []);
  const failures = uniqueStrings(evidence.failures ?? []);
  if (!files.length && !checks.length && !failures.length) return null;

  if (status === "completed") {
    return {
      tone: "ok",
      headline: isSplitSmall ? "拆小修复完成" : "代码修改完成",
      detail: files.length
        ? `已处理 ${files.length} 个文件，验证结果可查看。`
        : isSplitSmall ? "已完成一个受限的小修复，验证结果可查看。" : "代码处理已完成，验证结果可查看。",
      files,
      checks,
      failures,
    };
  }

  if (status === "completed_unverified" || status === "incomplete") {
    return {
      tone: "warn",
      headline: isSplitSmall ? "拆小修复未闭环" : "代码改了，但还没闭环",
      detail: files.length
        ? `已看到 ${files.length} 个文件变化，还缺少足够验证。`
        : "已经有动作，但还没有足够验证证明代码已经改好。",
      files,
      checks,
      failures,
    };
  }

  return {
    tone: "error",
    headline: isSplitSmall ? "拆小修复没完成" : "代码修改没完成",
    detail: failures[0] || (isSplitSmall ? "这次拆小仍然没有产生可用代码改动。" : "这轮没有产生可用代码改动。"),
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
  const intent = message.plan?.intent;
  if (intent !== "browser_action") return null;

  const status = message.taskAssessment
    ? normalizeTaskStatus(message.taskAssessment.status || "unknown", message.text)
    : "completed";
  if (!["completed", "completed_unverified"].includes(status)) return null;

  const args = message.plan?.args ?? {};
  const evidence = message.taskAssessment?.evidence;
  const webQueries = uniqueStrings(evidence?.web_queries ?? []);
  const browserActions = uniqueStrings(evidence?.browser_actions ?? []);
  const sources = uniqueStrings([
    ...webQueries.filter(isHttpUrl),
    ...toolResultUrls(message.toolCalls),
  ]);
  const searchTerms = webQueries.filter((item) => !isHttpUrl(item));
  const verified = Boolean(
    message.taskAssessment?.evidence?.verification?.length
    || sources.length
    || browserActions.length,
  );

  if (intent === "browser_action") {
    const target = stringArg(args, "query") || stringArg(args, "url") || browserActions[0] || "浏览器目标";
    const isSearch = stringArg(args, "query") || message.plan?.tool === "browser_search";
    return {
      tone: "browser",
      headline: isSearch ? "浏览器已搜索" : "浏览器已打开",
      detail: sources.length
        ? "已经把页面打开到浏览器，目标地址可展开查看。"
        : "已经把动作发给浏览器；如果窗口没有弹出，可以复制目标再试。",
      target,
      sources,
      browserActions: browserActions.length ? browserActions : [target],
      verified,
    };
  }

  const target = stringArg(args, "query") || searchTerms[0] || "资料搜索";
  return {
    tone: "research",
    headline: "结果已整理",
    detail: sources.length
      ? `已完成 ${sources.length} 次检索，正文里是整理后的结果。`
      : "已跑过搜索，正文里是这轮能整理出的结果。",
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
  if (message.plan?.intent === "fast_research") return null;

  const runWork = buildTaskWorkFromRun(message);
  if (runWork) return runWork;

  const assessment = message.taskAssessment;
  const contract = message.taskContract;
  const evidence = assessment?.evidence;
  if (!assessment || !contract || !evidence) return null;
  if (!contract.requires_tools && !(evidence.tools_used?.length)) return null;

  const filesRead = uniqueStrings(evidence.files_read ?? []);
  const filesChanged = uniqueStrings([
    ...(evidence.files_changed ?? []),
    ...(evidence.artifacts ?? []),
  ]);
  const commands = uniqueStrings(evidence.commands_run ?? []);
  const webQueries = uniqueStrings(evidence.web_queries ?? []);
  const browserActions = uniqueStrings(evidence.browser_actions ?? []);
  const checks = uniqueStrings(evidence.verification ?? []);
  const failures = uniqueStrings(evidence.failures ?? []);
  const didAnything = filesRead.length
    || filesChanged.length
    || commands.length
    || webQueries.length
    || browserActions.length
    || checks.length
    || failures.length
    || (evidence.tools_used?.length ?? 0);
  if (!didAnything) return null;

  const status = normalizeTaskStatus(assessment.status || "unknown", message.text);
  const tone: TaskWork["tone"] =
    status === "completed" || status === "answered" ? "ok"
      : status === "blocked" || status === "stalled" ? "error"
      : "warn";
  const steps = evidence.tools_used?.length ?? 0;
  const objective = contract.objective || message.plan?.reason || "这轮任务";
  const headline = tone === "ok"
    ? "已完成"
    : tone === "warn"
      ? "还差确认"
      : "没跑通";
  const detailParts = [
    steps ? `${steps} 个动作` : "",
    filesChanged.length ? `处理 ${filesChanged.length} 个文件` : "",
    commands.length ? `运行 ${commands.length} 条命令` : "",
    checks.length ? `检查 ${checks.length} 项` : "",
  ].filter(Boolean);
  const detail = `${objective}${detailParts.length ? ` · ${detailParts.join(" · ")}` : ""}`;

  return {
    tone,
    headline,
    detail,
    filesRead,
    filesChanged,
    commands,
    webQueries,
    browserActions,
    checks,
    failures,
  };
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
  const checks = uniqueStrings([
    ...(evidence.verification ?? []),
    ...(run.verification?.checks ?? []),
  ]);
  const failures = uniqueStrings([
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

  const status = normalizeTaskStatus(run.status || "unknown", run.user_result || message.text);
  const tone: TaskWork["tone"] =
    status === "completed" || status === "answered" ? "ok"
      : status === "blocked" || status === "stalled" || status === "failed" ? "error"
      : "warn";
  const objective = run.objective || message.plan?.reason || "这轮任务";
  const headline = taskRunHeadline(run.kind, tone);
  const summary = run.verification?.status === "not_required"
    ? ""
    : (run.verification?.summary || run.failure?.summary || "");
  const detailParts = [
    filesChanged.length ? `处理 ${filesChanged.length} 个文件` : "",
    commands.length ? `运行 ${commands.length} 条命令` : "",
    webQueries.length ? `检索 ${webQueries.length} 次` : "",
    browserActions.length ? `完成 ${browserActions.length} 次浏览器动作` : "",
    checks.length ? `检查 ${checks.length} 项` : "",
    actionLabels.length && !summary ? actionLabels.slice(0, 2).join("，") : "",
  ].filter(Boolean);
  const detail = [
    objective,
    summary,
    detailParts.join(" · "),
  ].filter(Boolean).join(" · ");

  return {
    tone,
    headline,
    detail,
    filesRead,
    filesChanged,
    commands,
    webQueries,
    browserActions,
    checks,
    failures,
  };
}

function taskRunHeadline(kind: string, tone: TaskWork["tone"]): string {
  if (kind === "code_work") {
    if (tone === "ok") return "代码任务已处理";
    if (tone === "warn") return "代码任务待确认";
    return "代码任务没跑通";
  }
  if (kind === "research") {
    if (tone === "ok") return "结果已整理";
    if (tone === "warn") return "结果待确认";
    return "搜索没跑通";
  }
  if (kind === "browser_work") {
    if (tone === "ok") return "浏览器动作已完成";
    if (tone === "warn") return "浏览器动作待确认";
    return "浏览器动作没跑通";
  }
  if (tone === "ok") return "已完成";
  if (tone === "warn") return "还差确认";
  return "没跑通";
}

function toolResultUrls(toolCalls?: ChatMessage["toolCalls"]): string[] {
  const urls: string[] = [];
  for (const call of toolCalls ?? []) {
    const payload = unwrapToolResult(call.result);
    if (!payload || typeof payload !== "object") continue;
    const url = payload["url"];
    if (typeof url === "string" && isHttpUrl(url)) urls.push(url);
  }
  return uniqueStrings(urls);
}

function unwrapToolResult(result: unknown): Record<string, unknown> | null {
  if (!result || typeof result !== "object") return null;
  const record = result as Record<string, unknown>;
  const nested = record.result;
  if (nested && typeof nested === "object") return nested as Record<string, unknown>;
  return record;
}

function stringArg(args: Record<string, unknown>, key: string): string {
  const value = args[key];
  return typeof value === "string" ? value.trim() : "";
}
