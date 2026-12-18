export type AutomationMode = "LIVE" | "DRY_RUN" | "PAUSED";
export type RoomType = "single" | "double" | "family";
export type SeverityLevel = "CRITICAL" | "SOON" | "OK";
export type VerificationStatus =
  | "PENDING"
  | "CONFIRMED"
  | "UNCONFIRMED"
  | "MISMATCH"
  | "DRY_RUN"
  | "BLOCKED";

export interface Telemetry {
  readonly hotel_time: string;
  readonly real_elapsed_sec: number;
  readonly speed_ratio: number;
  readonly mode: AutomationMode;
  readonly api_req_per_sec: number;
  readonly circuit_open: boolean;
  readonly llm_healthy: boolean;
  readonly llm_error: string | null;
  readonly polling_lagging: boolean;
  readonly reconcile_mismatches: number;
  readonly api_error_banner: string | null;
}

export interface RoomDto {
  readonly room: string;
  readonly floor: number;
  readonly type: RoomType;
  readonly occupied_by: string | null;
  readonly clean: boolean;
  readonly cleaner_inside: boolean;
  readonly repair_inside: boolean;
  readonly blocked: boolean;
  readonly reserved_for: string | null;
}

export interface BookingDto {
  readonly booking_id: string;
  readonly guest: string;
  readonly room_type: RoomType;
  readonly children: number;
  readonly step_free: boolean;
  readonly nights: number;
  readonly status: string;
  readonly room: string | null;
  readonly comment: string;
  readonly arrival_min: number | null;
  readonly arrived_min: number | null;
}

export interface DeadlineDto {
  readonly kind: string;
  readonly label: string;
  readonly hotel_deadline: string;
  readonly real_seconds_left: number;
  readonly severity: SeverityLevel;
}

export interface GuestMessageDto {
  readonly message_id: string;
  readonly booking_id: string | null;
  readonly room: string | null;
  readonly guest: string;
  readonly text: string;
  readonly received_min: number;
  readonly deadline_min: number;
  readonly fast_path_safety: boolean;
  readonly draft_reply: string | null;
  readonly reply_sent: boolean;
  readonly reply_verified: boolean;
  readonly reply_topics: readonly string[];
  readonly reply_escalate: boolean;
  readonly validator_passed: boolean | null;
  readonly validator_reasons: readonly string[];
}

export interface PlannedActionDto {
  readonly action_type: "assign" | "clean" | "repair" | "reply";
  readonly idempotency_key: string;
  readonly target: string;
  readonly reason_code: string;
  readonly why: string;
}

export interface PendingNoticeDto {
  readonly notice_id: string;
  readonly text: string;
  readonly deadline_hotel: string;
  readonly real_seconds_left: number;
  readonly summary: string;
  readonly unsure_about: readonly string[];
  readonly diff_lines: readonly string[];
  readonly proposed_actions: readonly PlannedActionDto[];
}

export interface DecisionDto {
  readonly decision_id: string;
  readonly hotel_time: string;
  readonly real_time: string;
  readonly action_type: string;
  readonly target: string;
  readonly reason_code: string;
  readonly why: string;
  readonly inputs: Record<string, unknown>;
  readonly rejected: readonly string[];
  readonly verification: VerificationStatus;
  readonly verification_detail: string;
}

export interface ShadowScoreDto {
  readonly arrivals_score: number;
  readonly comments_score: number;
  readonly cleaning_score: number;
  readonly messages_repairs_score: number;
  readonly notice_score: number;
  readonly total_score: number;
  readonly notes: readonly string[];
}

export interface DashboardSnapshot {
  readonly telemetry: Telemetry;
  readonly rooms: readonly RoomDto[];
  readonly bookings: readonly BookingDto[];
  readonly deadlines: readonly DeadlineDto[];
  readonly messages: readonly GuestMessageDto[];
  readonly pending_notices: readonly PendingNoticeDto[];
  readonly decisions: readonly DecisionDto[];
  readonly score: ShadowScoreDto;
}

export interface ManualActionResponse {
  readonly ok: boolean;
  readonly warnings?: readonly string[];
}
