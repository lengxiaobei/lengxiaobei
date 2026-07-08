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
  detailsOpen,
  hasDetails,
  onToggleDetails,
}: CompactTaskReply & {
  detailsOpen: boolean;
  hasDetails: boolean;
  onToggleDetails: () => void;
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
      {hasDetails && (
        <button
          type="button"
          className="task-brief-toggle"
          onClick={onToggleDetails}
        >
          {detailsOpen ? "收起执行详情" : "查看执行详情"}
        </button>
      )}
    </div>
  );
}

export function presentationTone(tone: string): CompactTaskReply["tone"] {
  if (tone === "ok" || tone === "warn" || tone === "error") return tone;
  return "warn";
}
