import type { ChatMessage } from "../../stores/chatStore";

export function taskEvidenceSummary(assessment: NonNullable<ChatMessage["taskAssessment"]>): string {
  const evidence = assessment.evidence;
  const parts = [
    evidence?.files_read?.length ? `${evidence.files_read.length} 个文件` : "",
    evidence?.commands_run?.length ? `${evidence.commands_run.length} 条命令` : "",
    evidence?.web_queries?.length ? `${evidence.web_queries.length} 次检索` : "",
    evidence?.browser_actions?.length ? `${evidence.browser_actions.length} 次浏览器动作` : "",
    evidence?.artifacts?.length ? `${evidence.artifacts.length} 个产物` : "",
    evidence?.verification?.length ? `${evidence.verification.length} 项检查` : "",
    evidence?.failures?.length ? `${evidence.failures.length} 个问题` : "",
  ];
  return parts.filter(Boolean).join(" · ");
}
