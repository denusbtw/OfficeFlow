import { ApiError, errorMessage } from "../../api/client";
import { getLocale, hasKey, translate } from "../../i18n";

/** Text for an AI service error code, or null when there is no specific one. */
export function aiCodeText(code: string | null | undefined): string | null {
  const key = `ai.err.${code}`;
  return code && hasKey(key) ? translate(getLocale(), key) : null;
}

/** User-facing text for AI service failures; unknown codes fall back to the server message. */
export function aiError(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 403) return translate(getLocale(), "ai.denied");
    const specific = aiCodeText(e.code);
    if (specific) return specific;
    if (e.code === "stream_interrupted") return translate(getLocale(), "ai.interrupted");
    if (e.status === 504 || e.status === 502 || e.status === 503 || e.code === "network_error") return translate(getLocale(), "ai.unavailable");
  }
  return errorMessage(e);
}
