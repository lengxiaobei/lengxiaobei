import { Check, ChevronDown, ChevronUp } from "lucide-react";
import { useState } from "react";
import type { ChatMessage } from "../../stores/chatStore";

export function InternalExecutionDetails({ toolCalls }: { toolCalls: NonNullable<ChatMessage["toolCalls"]> }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="tool-details">
      <button
        className="tool-details-toggle"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
      >
        {open ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
        执行记录
        <span>{toolCalls.length} 步</span>
      </button>
      {open && (
        <div className="tool-calls-strip">
          {toolCalls.map((tc, index) => (
            <div className="tool-call-card" key={`${tc.name}-${index}`}>
              <div className="tool-call-summary">
                <div className="tool-call-name">
                  <Check size={13} />
                  <span>{executionStepLabel(tc.name)}</span>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function executionStepLabel(name: string): string {
  if (name.startsWith("filesystem_") || name === "list_files") return "处理本地文件";
  if (name.startsWith("shell_")) return "运行本地命令";
  if (name.startsWith("browser") || name.startsWith("web_")) return "查阅网页";
  if (name === "code_search") return "搜索代码";
  if (name === "code_engineer") return "处理代码";
  if (name.startsWith("memory_")) return "检索记忆";
  if (name.startsWith("local_agent_")) return "调用本地能力";
  if (name === "todo") return "记录待办";
  if (name === "send_message") return "发送消息";
  return "执行动作";
}
