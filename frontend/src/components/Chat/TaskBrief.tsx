import { AlertTriangle, Check, Clock } from "lucide-react";

export type CompactTaskReply = {
  title: string;
  detail: string;
  tone: "ok" | "warn" | "error";
};

export function TaskBrief({
  title,
  detail,
  tone,
  rawOpen,
  hasRaw,
  onToggleRaw,
}: CompactTaskReply & {
  rawOpen: boolean;
  hasRaw: boolean;
  onToggleRaw: () => void;
}) {
  const Icon = tone === "error" ? AlertTriangle : tone === "warn" ? Clock : Check;
  return (
    <div className={`task-brief task-brief-${tone}`}>
      <div className="task-brief-main">
        <Icon size={14} />
        <div>
          <strong>{title}</strong>
          <span>{detail}</span>
        </div>
      </div>
      {hasRaw && (
        <button
          type="button"
          className="task-brief-toggle"
          onClick={onToggleRaw}
        >
          {rawOpen ? "收起原文" : "查看原文"}
        </button>
      )}
    </div>
  );
}

export function presentationTone(tone: string): CompactTaskReply["tone"] {
  if (tone === "ok" || tone === "warn" || tone === "error") return tone;
  return "warn";
}
