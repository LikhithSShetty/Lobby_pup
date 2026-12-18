import {
  AlertTriangle,
  Bot,
  Building2,
  Clock,
  FileText,
  Pause,
  Play,
  Radio,
  Server,
  Timer,
} from "lucide-react";

import type { AutomationMode, Telemetry } from "../types";
import { formatShiftElapsed } from "../utils/time";

interface TopBarProps {
  readonly telemetry: Telemetry;
  readonly sseConnected: boolean;
  readonly onSetMode: (mode: AutomationMode) => void;
  readonly onOpenReview: () => void;
}

const MODES: readonly {
  readonly mode: Exclude<AutomationMode, "DRY_RUN">;
  readonly label: string;
  readonly hint?: string;
}[] = [
  { mode: "LIVE", label: "AUTO-PILOT ON", hint: "Shortcut: P to toggle hold" },
  { mode: "PAUSED", label: "MANUAL HOLD", hint: "Shortcut: P" },
];

function ModeIcon({ mode }: { readonly mode: Exclude<AutomationMode, "DRY_RUN"> }): React.JSX.Element {
  if (mode === "LIVE") return <Play size={13} strokeWidth={2.5} />;
  return <Pause size={13} strokeWidth={2.5} />;
}

export function TopBar({
  telemetry,
  sseConnected,
  onSetMode,
  onOpenReview,
}: TopBarProps): React.JSX.Element {
  return (
    <>
      <header className="topbar" role="banner">
        <div className="topbar-row">
          <div className="brand-group">
            <span className="brand-title">
              <Building2 size={16} strokeWidth={2.5} />
              LobbyPup
            </span>
            <span className={`nb-pill ${sseConnected ? "mint" : "coral"}`}>
              <Radio size={12} strokeWidth={2.5} />
              {sseConnected ? "LIVE FEED" : "RECONNECTING"}
            </span>
            <span className="nb-pill">
              <Clock size={12} strokeWidth={2.5} />
              HOTEL {telemetry.hotel_time}
            </span>
            <span className="nb-pill" title="Time elapsed in current shift">
              <Timer size={12} strokeWidth={2.5} />
              SHIFT {formatShiftElapsed(telemetry.real_elapsed_sec)}
            </span>
          </div>

          <div className="controls-group">
            <span className={`nb-pill ${telemetry.circuit_open ? "coral" : "mint"}`}>
              <Server size={12} strokeWidth={2.5} />
              {telemetry.circuit_open ? "PMS SYNC ISSUE" : "PMS CONNECTED"}
            </span>
            <span
              className={`nb-pill ${telemetry.llm_healthy ? "mint" : "yellow"}`}
              title={telemetry.llm_error ?? undefined}
            >
              <Bot size={12} strokeWidth={2.5} />
              AUTO-REPLY: {telemetry.llm_healthy ? "AI" : "TEMPLATES"}
            </span>
            {telemetry.reconcile_mismatches > 0 && (
              <span className="nb-pill coral">
                <AlertTriangle size={12} strokeWidth={2.5} />
                SYNC DRIFT: {telemetry.reconcile_mismatches}
              </span>
            )}
            <div className="mode-switch" role="group" aria-label="Desk Automation Mode">
              {MODES.map((item) => (
                <button
                  key={item.mode}
                  type="button"
                  title={item.hint}
                  className={`nb-btn ${telemetry.mode === item.mode ? "active" : ""}`}
                  onClick={() => onSetMode(item.mode)}
                >
                  <ModeIcon mode={item.mode} />
                  {item.label}
                </button>
              ))}
            </div>
            <button type="button" className="nb-btn sky" onClick={onOpenReview}>
              <FileText size={13} strokeWidth={2.5} />
              SHIFT HANDOVER
            </button>
          </div>
        </div>
      </header>

      {telemetry.api_error_banner !== null && telemetry.api_error_banner !== "" && (
        <div className="alert-strip" role="alert">
          <AlertTriangle size={15} strokeWidth={2.5} />
          PMS ALERT: {telemetry.api_error_banner}
        </div>
      )}
    </>
  );
}
