import { useState } from "react";
import {
  AlertTriangle,
  Ban,
  BookmarkCheck,
  CheckCircle2,
  Layers,
  Sparkles,
  UserCheck,
  Wrench,
} from "lucide-react";

import type { BookingDto, GuestMessageDto, RoomDto } from "../types";
import { parseHotelMinutes } from "../utils/time";

interface FloorPlanProps {
  readonly rooms: readonly RoomDto[];
  readonly bookings: readonly BookingDto[];
  readonly messages: readonly GuestMessageDto[];
  readonly pendingNoticesCount: number;
  readonly currentHotelTime: string;
  readonly onSelectRoom: (roomId: string) => void;
}

type RoomFilter = "ALL" | "CLEAN_FREE" | "OCCUPIED" | "DIRTY" | "CREW" | "BLOCKED";

interface RoomVisualState {
  readonly className: string;
  readonly filterKey: RoomFilter;
  readonly label: string;
  readonly icon: React.JSX.Element;
}

function getRoomVisualState(room: RoomDto): RoomVisualState {
  if (room.blocked) {
    return {
      className: "blocked",
      filterKey: "BLOCKED",
      label: "BLOCKED",
      icon: <Ban size={13} strokeWidth={2.5} />,
    };
  }
  if (room.cleaner_inside) {
    return {
      className: "cleaning",
      filterKey: "CREW",
      label: "CLEANING",
      icon: <Sparkles size={13} strokeWidth={2.5} />,
    };
  }
  if (room.repair_inside) {
    return {
      className: "repair",
      filterKey: "CREW",
      label: "REPAIR",
      icon: <Wrench size={13} strokeWidth={2.5} />,
    };
  }
  if (room.occupied_by !== null) {
    return {
      className: "occupied",
      filterKey: "OCCUPIED",
      label: `OCC ${room.occupied_by}`,
      icon: <UserCheck size={13} strokeWidth={2.5} />,
    };
  }
  if (!room.clean) {
    return {
      className: "dirty",
      filterKey: "DIRTY",
      label: "DIRTY",
      icon: <AlertTriangle size={13} strokeWidth={2.5} />,
    };
  }
  if (room.reserved_for !== null) {
    return {
      className: "clean-free",
      filterKey: "CLEAN_FREE",
      label: `RES ${room.reserved_for}`,
      icon: <BookmarkCheck size={13} strokeWidth={2.5} />,
    };
  }
  return {
    className: "clean-free",
    filterKey: "CLEAN_FREE",
    label: "CLEAN-FREE",
    icon: <CheckCircle2 size={13} strokeWidth={2.5} />,
  };
}

const FILTER_OPTIONS: readonly { readonly key: RoomFilter; readonly label: string }[] = [
  { key: "ALL", label: "ALL" },
  { key: "CLEAN_FREE", label: "FREE" },
  { key: "OCCUPIED", label: "OCCUPIED" },
  { key: "DIRTY", label: "DIRTY" },
  { key: "CREW", label: "CREW" },
  { key: "BLOCKED", label: "BLOCKED" },
];

export function FloorPlan({
  rooms,
  bookings,
  messages,
  pendingNoticesCount,
  currentHotelTime,
  onSelectRoom,
}: FloorPlanProps): React.JSX.Element {
  const [roomFilter, setRoomFilter] = useState<RoomFilter>("ALL");

  const cleanersBusy = rooms.filter((r) => r.cleaner_inside).length;
  const repairersBusy = rooms.filter((r) => r.repair_inside).length;
  const cleanFreeCount = rooms.filter(
    (r) => r.clean && r.occupied_by === null && !r.blocked && r.reserved_for === null,
  ).length;
  const occupiedCount = rooms.filter((r) => r.occupied_by !== null).length;
  const occupancyPct = rooms.length === 0 ? 0 : Math.round((occupiedCount / rooms.length) * 100);

  const currentHotelMin = parseHotelMinutes(currentHotelTime);
  const waitingArrivals = bookings.filter((b) => b.status === "arrived" && b.arrived_min !== null);
  const avgWaitMin =
    currentHotelMin !== null && waitingArrivals.length > 0
      ? Math.round(
          waitingArrivals.reduce(
            (sum, b) => sum + Math.max(0, currentHotelMin - (b.arrived_min ?? currentHotelMin)),
            0,
          ) / waitingArrivals.length,
        )
      : 0;

  const openEscalations =
    messages.filter((m) => (m.reply_escalate || m.fast_path_safety) && !m.reply_sent).length +
    pendingNoticesCount;

  const grouped = new Map<number, RoomDto[]>();
  for (const room of rooms) {
    const existing = grouped.get(room.floor);
    if (existing === undefined) {
      grouped.set(room.floor, [room]);
    } else {
      existing.push(room);
    }
  }

  const floors = Array.from(grouped.keys()).sort((a, b) => b - a);

  return (
    <section className="nb-card" aria-label="Floor Plan">
      <div className="panel-header">
        <h2 className="panel-title">
          <Layers size={16} strokeWidth={2.5} />
          Floor Plan Matrix
        </h2>
        <span className="nb-pill sky">
          OCCUPANCY {occupancyPct}% ({occupiedCount}/{rooms.length})
        </span>
      </div>

      <div className="toolbar-strip">
        <div className="filter-pills" role="group" aria-label="Filter rooms by status">
          {FILTER_OPTIONS.map((opt) => (
            <button
              key={opt.key}
              type="button"
              className={`nb-btn sm ${roomFilter === opt.key ? "active" : ""}`}
              onClick={() => setRoomFilter(opt.key)}
            >
              {opt.label}
            </button>
          ))}
        </div>
        <div className="filter-pills">
          <span className="nb-pill lilac">
            <Sparkles size={11} strokeWidth={2.5} />
            CLEANERS {cleanersBusy}/2
          </span>
          <span className="nb-pill lilac">
            <Wrench size={11} strokeWidth={2.5} />
            REPAIR {repairersBusy}/1
          </span>
          <span className="nb-pill mint">
            <CheckCircle2 size={11} strokeWidth={2.5} />
            READY {cleanFreeCount}
          </span>
        </div>
      </div>

      <div className="floor-stack">
        {floors.length === 0 ? (
          <div className="nb-pill yellow">WAITING FOR /ROOMS SNAPSHOT...</div>
        ) : (
          floors.map((floor) => {
            const floorRooms = grouped.get(floor) ?? [];
            return (
              <div key={floor} className="floor-row">
                <div className="floor-badge">
                  <span>FLOOR {floor}</span>
                  {floor === 1 && <span className="nb-pill mint">STEP-FREE</span>}
                </div>
                {floorRooms.map((room) => {
                  const visual = getRoomVisualState(room);
                  const typeGlyph = room.type.charAt(0).toUpperCase();
                  const dimmed = roomFilter !== "ALL" && visual.filterKey !== roomFilter;
                  return (
                    <button
                      key={room.room}
                      type="button"
                      className={`room-tile ${visual.className} ${dimmed ? "dimmed" : ""}`}
                      onClick={() => onSelectRoom(room.room)}
                    >
                      <div className="room-tile-head">
                        <span>{room.room}</span>
                        <span className="room-type-tag">{typeGlyph}</span>
                      </div>
                      <div className="room-state-line">
                        {visual.icon}
                        <span className="room-state-text">{visual.label}</span>
                      </div>
                    </button>
                  );
                })}
              </div>
            );
          })
        )}
      </div>

      <div className="kpi-grid" aria-label="Operational KPIs">
        <div className="score-mini">
          OCCUPANCY <strong>{occupancyPct}%</strong>
        </div>
        <div className="score-mini">
          AVG CHECK-IN WAIT <strong>{avgWaitMin}m</strong>
        </div>
        <div className="score-mini">
          ROOMS READY <strong>{cleanFreeCount}</strong>
        </div>
        <div className={`score-mini ${openEscalations > 0 ? "alert" : ""}`}>
          OPEN ESCALATIONS <strong>{openEscalations}</strong>
        </div>
      </div>
    </section>
  );
}
