import { useEffect, useState } from "react";
import {
  AlertTriangle,
  Ban,
  BedDouble,
  CheckCircle2,
  SlidersHorizontal,
  Sparkles,
  UserCheck,
  Wrench,
  X,
} from "lucide-react";

import type { BookingDto, RoomDto } from "../types";

interface RoomDrawerProps {
  readonly room: RoomDto | null;
  readonly bookings: readonly BookingDto[];
  readonly onClose: () => void;
  readonly onAssign: (bookingId: string, roomId: string, force: boolean) => Promise<string>;
  readonly onClean: (roomId: string, force: boolean) => Promise<string>;
  readonly onRepair: (roomId: string, force: boolean) => Promise<string>;
}

export function RoomDrawer({
  room,
  bookings,
  onClose,
  onAssign,
  onClean,
  onRepair,
}: RoomDrawerProps): React.JSX.Element | null {
  const activeBookings = bookings.filter(
    (b) => b.status !== "cancelled" && b.status !== "checked_out",
  );
  const [selectedBooking, setSelectedBooking] = useState<string>("");
  const [force, setForce] = useState<boolean>(false);
  const [feedback, setFeedback] = useState<string>("");

  useEffect(() => {
    const first = activeBookings[0];
    if (first !== undefined && selectedBooking === "") {
      setSelectedBooking(first.booking_id);
    }
  }, [activeBookings, selectedBooking]);

  useEffect(() => {
    setFeedback("");
    setForce(false);
  }, [room?.room]);

  if (room === null) {
    return null;
  }

  const runAction = async (fn: () => Promise<string>): Promise<void> => {
    try {
      const msg = await fn();
      setFeedback(msg);
    } catch (err: unknown) {
      setFeedback(`BLOCKED: ${err instanceof Error ? err.message : "Validation failed"}`);
    }
  };

  return (
    <aside className="drawer-backdrop" role="dialog" aria-modal="true" aria-label="Room Details">
      <div className="drawer-panel">
        <div className="panel-header">
          <h2 className="panel-title">
            <BedDouble size={16} strokeWidth={2.5} />
            ROOM {room.room} · {room.type.toUpperCase()} (FL {room.floor})
          </h2>
          <button type="button" className="nb-btn sm" onClick={onClose}>
            <X size={13} strokeWidth={2.5} />
            CLOSE
          </button>
        </div>

        <div className="nb-card">
          <div className="tag-row">
            <span className={`nb-pill ${room.clean ? "mint" : "yellow"}`}>
              {room.clean ? <CheckCircle2 size={11} strokeWidth={2.5} /> : <AlertTriangle size={11} strokeWidth={2.5} />}
              {room.clean ? "CLEAN" : "DIRTY"}
            </span>
            <span className="nb-pill sky">
              <UserCheck size={11} strokeWidth={2.5} />
              OCC: {room.occupied_by ?? "NONE"}
            </span>
            {room.cleaner_inside && (
              <span className="nb-pill lilac">
                <Sparkles size={11} strokeWidth={2.5} />
                CLEANER INSIDE
              </span>
            )}
            {room.repair_inside && (
              <span className="nb-pill lilac">
                <Wrench size={11} strokeWidth={2.5} />
                REPAIR INSIDE
              </span>
            )}
            {room.blocked && (
              <span className="nb-pill coral">
                <Ban size={11} strokeWidth={2.5} />
                BLOCKED
              </span>
            )}
          </div>
          {room.reserved_for !== null && (
            <div style={{ fontFamily: "var(--mono)", fontSize: "12px" }}>
              Reserved for booking: <strong>{room.reserved_for}</strong>
            </div>
          )}
        </div>

        <div className="nb-card">
          <h3 className="panel-title" style={{ marginBottom: "10px" }}>
            <SlidersHorizontal size={14} strokeWidth={2.5} />
            Manual Operator Controls
          </h3>

          <div className="action-row" style={{ marginBottom: "10px" }}>
            <select
              className="nb-select"
              style={{ flex: 1 }}
              value={selectedBooking}
              onChange={(e) => setSelectedBooking(e.target.value)}
              aria-label="Select booking"
            >
              {activeBookings.length === 0 ? (
                <option value="">No active bookings</option>
              ) : (
                activeBookings.map((b) => (
                  <option key={b.booking_id} value={b.booking_id}>
                    {b.booking_id} ({b.guest !== "" ? b.guest : b.room_type})
                  </option>
                ))
              )}
            </select>
            <button
              type="button"
              className="nb-btn sky"
              disabled={selectedBooking === ""}
              onClick={() => void runAction(() => onAssign(selectedBooking, room.room, force))}
            >
              <UserCheck size={13} strokeWidth={2.5} />
              ASSIGN
            </button>
          </div>

          <div className="action-row" style={{ marginBottom: "10px" }}>
            <button
              type="button"
              className="nb-btn mint"
              onClick={() => void runAction(() => onClean(room.room, force))}
            >
              <Sparkles size={13} strokeWidth={2.5} />
              DISPATCH CLEAN
            </button>
            <button
              type="button"
              className="nb-btn yellow"
              onClick={() => void runAction(() => onRepair(room.room, force))}
            >
              <Wrench size={13} strokeWidth={2.5} />
              DISPATCH REPAIR
            </button>
          </div>

          <label style={{ display: "flex", alignItems: "center", gap: "8px", fontWeight: 700 }}>
            <input
              type="checkbox"
              checked={force}
              onChange={(e) => setForce(e.target.checked)}
            />
            Force despite guardrail warning
          </label>

          {feedback !== "" && (
            <div
              className={`nb-pill ${feedback.startsWith("BLOCKED") ? "coral" : "mint"}`}
              style={{ marginTop: "10px", width: "100%" }}
            >
              {feedback}
            </div>
          )}
        </div>
      </div>
    </aside>
  );
}
