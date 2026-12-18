import { AlertTriangle, Check, Siren, X } from "lucide-react";

import type { PendingNoticeDto } from "../types";
import { formatHotelMinutesLeft } from "../utils/time";

interface NoticeModalProps {
  readonly notice: PendingNoticeDto | null;
  readonly currentHotelTime: string;
  readonly onApprove: (noticeId: string) => Promise<void>;
  readonly onReject: (noticeId: string) => Promise<void>;
}

export function NoticeModal({
  notice,
  currentHotelTime,
  onApprove,
  onReject,
}: NoticeModalProps): React.JSX.Element | null {
  if (notice === null) {
    return null;
  }

  const timeLeftLabel = formatHotelMinutesLeft(notice.deadline_hotel, currentHotelTime);

  return (
    <section
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Notice Center"
    >
      <div className="modal-window">
        <div className="panel-header">
          <h2 className="panel-title">
            <Siren size={18} strokeWidth={2.5} />
            URGENT NOTICE CENTER
          </h2>
          <span className="nb-pill coral">
            {timeLeftLabel} (DUE {notice.deadline_hotel})
          </span>
        </div>

        <div className="notice-raw">{notice.text}</div>

        <div className="notice-cols">
          <div className="nb-card">
            <h3 className="panel-title" style={{ marginBottom: "8px" }}>
              Parsed Constraint Diff
            </h3>
            {notice.diff_lines.length === 0 ? (
              <p>No direct constraint delta detected.</p>
            ) : (
              <ul>
                {notice.diff_lines.map((line, idx) => (
                  <li key={`${line}-${idx}`}>{line}</li>
                ))}
              </ul>
            )}

            {notice.unsure_about.length > 0 && (
              <div className="unsure-box">
                <div style={{ display: "flex", alignItems: "center", gap: "6px" }}>
                  <AlertTriangle size={14} strokeWidth={2.5} />
                  I&apos;m unsure about:
                </div>
                <ul>
                  {notice.unsure_about.map((item, idx) => (
                    <li key={`${item}-${idx}`}>{item}</li>
                  ))}
                </ul>
              </div>
            )}
          </div>

          <div className="nb-card">
            <h3 className="panel-title" style={{ marginBottom: "8px" }}>
              Proposed Action Plan
            </h3>
            {notice.proposed_actions.length === 0 ? (
              <p>No immediate room or staff moves required.</p>
            ) : (
              <ul>
                {notice.proposed_actions.map((action) => (
                  <li key={action.idempotency_key}>
                    <strong>{action.action_type.toUpperCase()}</strong> {action.target}:{" "}
                    {action.why}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>

        <div className="action-row" style={{ justifyContent: "flex-end", marginTop: "12px" }}>
          <button
            type="button"
            className="nb-btn mint"
            title="Shortcut: A"
            onClick={() => void onApprove(notice.notice_id)}
          >
            <Check size={14} strokeWidth={2.5} />
            APPROVE ALL (A)
          </button>
          <button
            type="button"
            className="nb-btn coral"
            onClick={() => void onReject(notice.notice_id)}
          >
            <X size={14} strokeWidth={2.5} />
            REJECT
          </button>
        </div>
      </div>
    </section>
  );
}
