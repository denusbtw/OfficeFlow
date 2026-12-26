import { ApiError, request } from "../../api/client";
import type { AiRun, ChatMessage } from "../../api/types";

export interface Reply { message: ChatMessage | null; run: AiRun }

/** POST a message to the SSE endpoint; `onDelta` receives the answer as it arrives. */
export async function streamMessage(
  conversationId: string, content: string, onDelta: (text: string) => void, signal: AbortSignal,
): Promise<Reply> {
  const res = await request("POST", `ai/conversations/${conversationId}/messages/stream`, {
    body: { content }, headers: { Accept: "text/event-stream" }, signal,
  });
  if (!res.body) throw new ApiError(0, "stream_interrupted", "The answer was interrupted.");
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
