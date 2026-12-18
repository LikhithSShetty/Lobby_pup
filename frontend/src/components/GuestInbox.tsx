import { useState } from "react";
import { Inbox, Pencil, Send, ShieldAlert, ShieldCheck, Siren, X } from "lucide-react";

import type { GuestMessageDto } from "../types";

interface GuestInboxProps {
  readonly messages: readonly GuestMessageDto[];
  readonly onManualReply: (messageId: string, text: string) => Promise<void>;
}

type InboxFilter = "ALL" | "ESCALATED" | "UNSENT";

export function GuestInbox({ messages, onManualReply }: GuestInboxProps): React.JSX.Element {
  const [filter, setFilter] = useState<InboxFilter>("ALL");
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draftText, setDraftText] = useState<string>("");
  const [feedback, setFeedback] = useState<string | null>(null);

  const visibleMessages = messages.filter((msg) => {
    const escalated = msg.reply_escalate || msg.fast_path_safety;
    if (filter === "ESCALATED") return escalated;
    if (filter === "UNSENT") return !msg.reply_sent;
    return true;
  });

  const handleOpenEditor = (msg: GuestMessageDto): void => {
    setEditingId(msg.message_id);
    setDraftText(msg.draft_reply ?? "");
    setFeedback(null);
  };

  const handleSend = async (messageId: string): Promise<void> => {
    try {
      setFeedback(null);
      await onManualReply(messageId, draftText);
      setEditingId(null);
    } catch (err: unknown) {
      setFeedback(err instanceof Error ? err.message : "Reply held by policy check");
    }
  };

  return (
    <aside className="nb-card" aria-label="Guest Inbox">
      <div className="panel-header">
        <h2 className="panel-title">
          <Inbox size={16} strokeWidth={2.5} />
          Guest Inbox
        </h2>
        <span className="nb-pill">{messages.length} MSGS</span>
      </div>

      <div className="toolbar-strip">
        <div className="filter-pills" role="group" aria-label="Inbox filter">
          {(["ALL", "ESCALATED", "UNSENT"] as const).map((tab) => (
            <button
              key={tab}
              type="button"
              className={`nb-btn sm ${filter === tab ? "active" : ""}`}
              onClick={() => setFilter(tab)}
            >
              {tab}
            </button>
          ))}
        </div>
      </div>

      <div className="scroll-stack">
        {visibleMessages.length === 0 ? (
          <div className="nb-pill">NO MATCHING GUEST MESSAGES</div>
        ) : (
          visibleMessages.map((msg) => {
            const escalated = msg.reply_escalate || msg.fast_path_safety;
            return (
              <div key={msg.message_id} className={`msg-item ${escalated ? "escalated" : ""}`}>
                <div className="msg-meta">
                  <div>
                    <span className="msg-sender">
                      {msg.guest !== "" ? msg.guest : msg.message_id}
                    </span>
                    {msg.room !== null && <span className="msg-room-tag"> · RM {msg.room}</span>}
                  </div>
                  <div className="tag-row" style={{ marginBottom: 0 }}>
                    {escalated && (
                      <span className="nb-pill coral">
                        <Siren size={11} strokeWidth={2.5} />
                        ESCALATE
                      </span>
                    )}
                    {msg.validator_passed === true && (
                      <span className="nb-pill mint">
                        <ShieldCheck size={11} strokeWidth={2.5} />
                        POLICY CHECKED
                      </span>
                    )}
                    {msg.validator_passed === false && (
                      <span
                        className="nb-pill coral"
                        title={
                          msg.validator_reasons.length > 0
                            ? msg.validator_reasons.join(" | ")
                            : "Needs manual review before sending"
                        }
                      >
                        <ShieldAlert size={11} strokeWidth={2.5} />
                        POLICY HOLD
                      </span>
                    )}
                  </div>
                </div>

                <p className="msg-body">{msg.text}</p>

                <div className="tag-row">
                  {msg.reply_topics.map((topic) => (
                    <span key={topic} className="nb-pill sky">
                      {topic}
                    </span>
                  ))}
                </div>

                {msg.draft_reply !== null && (
                  <div className="msg-reply-box">
                    <strong>{msg.reply_sent ? "SENT:" : "DRAFT:"}</strong> {msg.draft_reply}
                  </div>
                )}

                {!msg.reply_sent && (
                  <div style={{ marginTop: "8px" }}>
                    {editingId === msg.message_id ? (
                      <div style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
                        <textarea
                          className="nb-textarea"
                          rows={3}
                          value={draftText}
                          onChange={(e) => setDraftText(e.target.value)}
                          aria-label="Manual reply text"
                        />
                        {feedback !== null && <div className="nb-pill coral">{feedback}</div>}
                        <div className="action-row">
                          <button
                            type="button"
                            className="nb-btn mint sm"
                            onClick={() => void handleSend(msg.message_id)}
                          >
                            <Send size={12} strokeWidth={2.5} />
                            Validate &amp; Send
                          </button>
                          <button
                            type="button"
                            className="nb-btn sm"
                            onClick={() => setEditingId(null)}
                          >
                            <X size={12} strokeWidth={2.5} />
                            Cancel
                          </button>
                        </div>
                      </div>
                    ) : (
                      <button
                        type="button"
                        className="nb-btn yellow sm"
                        onClick={() => handleOpenEditor(msg)}
                      >
                        <Pencil size={12} strokeWidth={2.5} />
                        Edit / Manual Reply
                      </button>
                    )}
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>
    </aside>
  );
}
