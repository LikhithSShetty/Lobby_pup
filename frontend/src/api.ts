import type { AutomationMode, ManualActionResponse } from "./types";

interface ApiErrorPayload {
  readonly detail?: { readonly reasons?: readonly string[] } | string;
}

/**
 * Send typed JSON POST requests to the FastAPI backend, extracting readable
 * validator rejection reasons rather than swallowing HTTP error bodies.
 */
async function postJson<TResponse>(url: string, body: Record<string, unknown>): Promise<TResponse> {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

  const parsed: unknown = await response.json();
  if (!response.ok) {
    const errPayload = parsed as ApiErrorPayload;
    if (
      typeof errPayload.detail === "object" &&
      errPayload.detail !== null &&
      Array.isArray(errPayload.detail.reasons)
    ) {
      throw new Error(errPayload.detail.reasons.join(" | "));
    }
    if (typeof errPayload.detail === "string") {
      throw new Error(errPayload.detail);
    }
    throw new Error(`Request failed (${response.status})`);
  }

  return parsed as TResponse;
}

export async function setAutomationMode(mode: AutomationMode): Promise<void> {
  await postJson<{ readonly mode: AutomationMode }>("/api/mode", { mode });
}

export async function approveNotice(noticeId: string): Promise<void> {
  await postJson<Record<string, unknown>>(`/api/notices/${encodeURIComponent(noticeId)}/approve`, {});
}

export async function rejectNotice(noticeId: string): Promise<void> {
  await postJson<Record<string, unknown>>(`/api/notices/${encodeURIComponent(noticeId)}/reject`, {});
}

export async function manualAssignRoom(
  bookingId: string,
  room: string,
  force: boolean,
): Promise<ManualActionResponse> {
  return postJson<ManualActionResponse>("/api/manual/assign", {
    booking_id: bookingId,
    room,
    force,
  });
}

export async function manualCleanRoom(room: string, force: boolean): Promise<ManualActionResponse> {
  return postJson<ManualActionResponse>("/api/manual/clean", { room, force });
}

export async function manualRepairRoom(room: string, force: boolean): Promise<ManualActionResponse> {
  return postJson<ManualActionResponse>("/api/manual/repair", { room, force });
}

export async function manualSendReply(messageId: string, text: string): Promise<ManualActionResponse> {
  return postJson<ManualActionResponse>("/api/manual/reply", { message_id: messageId, text });
}

export async function fetchReviewMarkdown(): Promise<string> {
  const response = await fetch("/api/review");
  if (!response.ok) {
    throw new Error(`Unable to fetch post-run review (${response.status})`);
  }
  return response.text();
}
