export type QueuedMessage = {
  id: string;
  text: string;
  displayText?: string;
};

export type QueueBySession = Record<string, QueuedMessage[]>;

export type QueuedDrain = {
  sessionId: string;
  message: QueuedMessage;
};

export function nextQueuedForSession(
  queueBySession: QueueBySession,
  sessionId: string | null | undefined,
): QueuedDrain | null {
  if (!sessionId) return null;
  const list = queueBySession[sessionId] || [];
  const message = list[0];
  return message ? { sessionId, message } : null;
}

export function popQueuedForSession(
  queueBySession: QueueBySession,
  sessionId: string,
): QueueBySession {
  const remaining = (queueBySession[sessionId] || []).slice(1);
  const nextMap = { ...queueBySession };
  if (remaining.length === 0) delete nextMap[sessionId];
  else nextMap[sessionId] = remaining;
  return nextMap;
}
