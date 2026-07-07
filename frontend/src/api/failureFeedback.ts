import { apiJson } from "./client";

export type FailureFeedbackSource =
  | "user_cancel"
  | "regenerate"
  | "edit_resend"
  | "bad_answer"
  | "didnt_act"
  | "tool_error"
  | "no_tool_call"
  | "stream_error";

type FailureFeedbackPayload = {
  source: FailureFeedbackSource;
  sessionId?: string | null;
  messageId?: string;
  userSignal?: string;
  userText?: string;
  assistantText?: string;
};

export async function recordFailureFeedback(payload: FailureFeedbackPayload): Promise<void> {
  await apiJson("/api/conversations/failure-events", {
    method: "POST",
    body: JSON.stringify({
      source: payload.source,
      session_id: payload.sessionId || "",
      message_id: payload.messageId || "",
      user_signal: payload.userSignal || payload.source,
      user_text: payload.userText || "",
      assistant_text: payload.assistantText || "",
    }),
  });
}
