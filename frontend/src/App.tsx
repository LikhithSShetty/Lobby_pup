import { useCallback, useEffect, useRef, useState } from "react";

import {
  approveNotice,
  fetchReviewMarkdown,
  manualAssignRoom,
  manualCleanRoom,
  manualRepairRoom,
  manualSendReply,
  rejectNotice,
  setAutomationMode,
} from "./api";
import { DeadlineRail } from "./components/DeadlineRail";
import { FloorPlan } from "./components/FloorPlan";
import { GuestInbox } from "./components/GuestInbox";
import { NoticeModal } from "./components/NoticeModal";
import { ReviewModal } from "./components/ReviewModal";
import { RoomDrawer } from "./components/RoomDrawer";
import { TopBar } from "./components/TopBar";
import { WhyFeed } from "./components/WhyFeed";
import type { AutomationMode, DashboardSnapshot } from "./types";

export function App(): React.JSX.Element {
  const [snapshot, setSnapshot] = useState<DashboardSnapshot | null>(null);
  const [sseConnected, setSseConnected] = useState<boolean>(false);
  const [selectedRoomId, setSelectedRoomId] = useState<string | null>(null);
  const [whyFilter, setWhyFilter] = useState<string>("");
  const [reviewMarkdown, setReviewMarkdown] = useState<string | null>(null);
  const searchInputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    let active = true;

    const loadInitial = async (): Promise<void> => {
      try {
        const res = await fetch("/api/state");
        if (res.ok && active) {
          const data: unknown = await res.json();
          setSnapshot(data as DashboardSnapshot);
        }
      } catch {
        // SSE stream will populate state on reconnect
      }
    };
    void loadInitial();

    const source = new EventSource("/api/stream");
    source.onopen = (): void => setSseConnected(true);
    source.onerror = (): void => setSseConnected(false);
    source.addEventListener("snapshot", (event: MessageEvent<string>): void => {
      setSseConnected(true);
      const parsed: unknown = JSON.parse(event.data);
      setSnapshot(parsed as DashboardSnapshot);
    });

    return () => {
      active = false;
      source.close();
    };
  }, []);

  const handleSetMode = useCallback(async (mode: AutomationMode): Promise<void> => {
    await setAutomationMode(mode);
  }, []);

  const activeNotice = snapshot?.pending_notices[0] ?? null;

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent): void => {
      const target = event.target;
      if (
        target instanceof HTMLElement &&
        (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT")
      ) {
        return;
      }

      if (event.key === "/") {
        event.preventDefault();
        searchInputRef.current?.focus();
      } else if (event.key === "Escape") {
        setSelectedRoomId(null);
        setReviewMarkdown(null);
      } else if (event.key.toLowerCase() === "p" && snapshot !== null) {
        const nextMode: AutomationMode =
          snapshot.telemetry.mode === "PAUSED" ? "LIVE" : "PAUSED";
        void handleSetMode(nextMode);
      } else if (event.key.toLowerCase() === "a" && activeNotice !== null) {
        void approveNotice(activeNotice.notice_id);
      }
    };

    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [activeNotice, handleSetMode, snapshot]);

  if (snapshot === null) {
    return (
      <main className="ops-shell">
        <div className="nb-card" style={{ background: "var(--yellow)" }}>
          <h1 className="panel-title">LobbyPup</h1>
          <p style={{ fontFamily: "var(--mono)", fontWeight: 700 }}>
            Connecting to hotel telemetry stream...
          </p>
        </div>
      </main>
    );
  }

  const selectedRoom =
    selectedRoomId === null
      ? null
      : (snapshot.rooms.find((r) => r.room === selectedRoomId) ?? null);

  return (
    <>
      <TopBar
        telemetry={snapshot.telemetry}
        sseConnected={sseConnected}
        onSetMode={(mode) => void handleSetMode(mode)}
        onOpenReview={() => void fetchReviewMarkdown().then(setReviewMarkdown)}
      />

      <NoticeModal
        notice={activeNotice}
        currentHotelTime={snapshot.telemetry.hotel_time}
        onApprove={approveNotice}
        onReject={rejectNotice}
      />

      <main className="ops-shell">
        <div className="main-grid">
          <DeadlineRail
            deadlines={snapshot.deadlines}
            currentHotelTime={snapshot.telemetry.hotel_time}
          />
          <FloorPlan
            rooms={snapshot.rooms}
            bookings={snapshot.bookings}
            messages={snapshot.messages}
            pendingNoticesCount={snapshot.pending_notices.length}
            currentHotelTime={snapshot.telemetry.hotel_time}
            onSelectRoom={setSelectedRoomId}
          />
          <GuestInbox
            messages={snapshot.messages}
            onManualReply={async (id, text) => {
              await manualSendReply(id, text);
            }}
          />
        </div>

        <WhyFeed
          decisions={snapshot.decisions}
          filterText={whyFilter}
          onFilterChange={setWhyFilter}
          searchInputRef={searchInputRef}
        />
      </main>

      <RoomDrawer
        room={selectedRoom}
        bookings={snapshot.bookings}
        onClose={() => setSelectedRoomId(null)}
        onAssign={async (bookingId, roomId, force) => {
          const res = await manualAssignRoom(bookingId, roomId, force);
          const warnings = res.warnings?.join("; ") ?? "";
          return warnings !== "" ? `Assigned (${warnings})` : `Assigned ${bookingId} -> ${roomId}`;
        }}
        onClean={async (roomId, force) => {
          await manualCleanRoom(roomId, force);
          return `Clean dispatched to ${roomId}`;
        }}
        onRepair={async (roomId, force) => {
          await manualRepairRoom(roomId, force);
          return `Repair dispatched to ${roomId}`;
        }}
      />

      <ReviewModal markdown={reviewMarkdown} onClose={() => setReviewMarkdown(null)} />
    </>
  );
}
