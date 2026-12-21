import { ApiError, CSRF_COOKIE, getOrganization } from "../../api/client";
import type { AiRun, ChatMessage } from "../../api/types";

export interface Reply { message: ChatMessage | null; run: AiRun }

/** POST a message to the SSE endpoint; `onDelta` receives the answer as it arrives. */
export async function streamMessage(
  conversationId: string, content: string, onDelta: (text: string) => void, signal: AbortSignal,
): Promise<Reply> {
  const headers: Record<string, string> = { Accept: "text/event-stream", "Content-Type": "application/json" };
  const csrf = document.cookie.split("; ").find((c) => c.startsWith(`${CSRF_COOKIE}=`));
  if (csrf) headers["X-CSRF-Token"] = decodeURIComponent(csrf.slice(CSRF_COOKIE.length + 1));
  const org = getOrganization();
  if (org) headers["X-Organization-Id"] = org;
  let res: Response;
  try {
    res = await fetch(new URL(`/api/v1/ai/conversations/${conversationId}/messages/stream`, window.location.origin), {
      method: "POST", headers, body: JSON.stringify({ content }), credentials: "same-origin", signal,
    });
  } catch (e) {
    if ((e as Error).name === "AbortError") throw e;
    throw new ApiError(0, "network_error", "Network error: the server could not be reached.");
  }
  if (!res.ok || !res.body) {
    const err = await res.json().then((d) => d?.error, () => null);
    throw new ApiError(res.status, err?.code ?? "error", err?.message ?? res.statusText, err?.details);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let text = "";
  let reply: Reply | null = null;
  for (;;) {
    const { done, value } = await reader.read();
    if (value) buffer += decoder.decode(value, { stream: true });
    const blocks = buffer.split("\n\n");
    buffer = blocks.pop() ?? "";
    for (const block of blocks) {
      const event = /^event: (.*)$/m.exec(block)?.[1];
      const data = /^data: (.*)$/m.exec(block)?.[1];
      if (!data) continue;
      if (event === "delta") {
        text += (JSON.parse(data) as { text: string }).text;
        onDelta(text);
      } else if (event === "done") reply = JSON.parse(data) as Reply;
    }
    if (done) break;
  }
  if (!reply) throw new ApiError(0, "stream_interrupted", "The answer was interrupted.");
  return reply;
}
