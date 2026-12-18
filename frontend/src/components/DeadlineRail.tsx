import { CheckCircle2, Clock, Siren, Timer } from "lucide-react";

import type { DeadlineDto } from "../types";
import { formatHotelMinutesLeft } from "../utils/time";

interface DeadlineRailProps {
  readonly deadlines: readonly DeadlineDto[];
  readonly currentHotelTime: string;
}

function SeverityIcon({ severity }: { readonly severity: DeadlineDto["severity"] }): React.JSX.Element {
  if (severity === "CRITICAL") return <Siren size={14} strokeWidth={2.5} />;
  if (severity === "SOON") return <Clock size={14} strokeWidth={2.5} />;
  return <CheckCircle2 size={14} strokeWidth={2.5} />;
}

export function DeadlineRail({
  deadlines,
  currentHotelTime,
}: DeadlineRailProps): React.JSX.Element {
  return (
    <aside className="nb-card" aria-label="Deadline Rail">
      <div className="panel-header">
        <h2 className="panel-title">
          <Timer size={16} strokeWidth={2.5} />
          Deadlines
        </h2>
        <span className="nb-pill">{deadlines.length} ACTIVE</span>
      </div>

      <div className="scroll-stack">
        {deadlines.length === 0 ? (
          <div className="nb-pill mint">
            <CheckCircle2 size={13} strokeWidth={2.5} />
            NO ACTIVE SLA TIMERS
          </div>
        ) : (
          deadlines.map((item, idx) => {
            const timeLeftLabel = formatHotelMinutesLeft(item.hotel_deadline, currentHotelTime);
            return (
              <div key={`${item.kind}-${item.label}-${idx}`} className={`deadline-item ${item.severity}`}>
                <div>
                  <div className="deadline-title">
                    <SeverityIcon severity={item.severity} />
                    <span>{item.severity}</span>
                    <span>·</span>
                    <span>{item.label}</span>
                  </div>
                  <div className="deadline-sub">Due {item.hotel_deadline}</div>
                </div>
                <span
                  className={`nb-pill ${
                    item.severity === "CRITICAL"
                      ? "coral"
                      : item.severity === "SOON"
                        ? "yellow"
                        : "mint"
                  }`}
                >
                  {timeLeftLabel}
                </span>
              </div>
            );
          })
        )}
      </div>
    </aside>
  );
}
