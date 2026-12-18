import { useState, type RefObject } from "react";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  Eye,
  Search,
  XCircle,
} from "lucide-react";

import type { DecisionDto } from "../types";

interface WhyFeedProps {
  readonly decisions: readonly DecisionDto[];
  readonly filterText: string;
  readonly onFilterChange: (value: string) => void;
  readonly searchInputRef: RefObject<HTMLInputElement | null>;
}

type ActionCategory = "ALL" | "assign" | "clean" | "repair" | "reply" | "notice";

function verificationBadgeClass(status: DecisionDto["verification"]): string {
  if (status === "CONFIRMED") return "mint";
  if (status === "MISMATCH" || status === "BLOCKED") return "coral";
  if (status === "UNCONFIRMED") return "yellow";
  return "";
}

function VerificationIcon({ status }: { readonly status: DecisionDto["verification"] }): React.JSX.Element {
  if (status === "CONFIRMED") return <CheckCircle2 size={11} strokeWidth={2.5} />;
  if (status === "MISMATCH" || status === "BLOCKED") return <XCircle size={11} strokeWidth={2.5} />;
  if (status === "DRY_RUN") return <Eye size={11} strokeWidth={2.5} />;
  return <AlertTriangle size={11} strokeWidth={2.5} />;
}

export function WhyFeed({
  decisions,
  filterText,
  onFilterChange,
  searchInputRef,
}: WhyFeedProps): React.JSX.Element {
  const [actionCat, setActionCat] = useState<ActionCategory>("ALL");

  const needle = filterText.trim().toLowerCase();
  const filtered = decisions.filter((d) => {
    if (actionCat !== "ALL" && d.action_type !== actionCat) return false;
    if (needle === "") return true;
    const haystack = `${d.action_type} ${d.target} ${d.reason_code} ${d.why}`.toLowerCase();
    return haystack.includes(needle);
  });

  return (
    <section className="nb-card" aria-label="Activity and Audit Log">
      <div className="panel-header">
        <h2 className="panel-title">
          <Activity size={16} strokeWidth={2.5} />
          Activity &amp; Audit Log ({filtered.length})
        </h2>

        <div className="action-row" style={{ alignItems: "center" }}>
          <div className="filter-pills" role="group" aria-label="Action type filter">
            {(["ALL", "assign", "clean", "repair", "reply", "notice"] as const).map((cat) => (
              <button
                key={cat}
                type="button"
                className={`nb-btn sm ${actionCat === cat ? "active" : ""}`}
                onClick={() => setActionCat(cat)}
              >
                {cat.toUpperCase()}
              </button>
            ))}
          </div>

          <div className="search-wrap">
            <Search size={14} strokeWidth={2.5} className="search-icon" />
            <input
              id="why-filter"
              name="why-filter"
              ref={searchInputRef}
              type="search"
              className="nb-input why-search"
              value={filterText}
              onChange={(e) => onFilterChange(e.target.value)}
              placeholder="Filter room, guest, or action ( / )"
              aria-label="Filter decision log"
            />
          </div>
        </div>
      </div>

      <div className="why-list">
        {filtered.length === 0 ? (
          <div className="nb-pill">NO MATCHING DECISIONS LOGGED</div>
        ) : (
          filtered.map((dec) => (
            <div key={dec.decision_id} className="why-item">
              <div className="tag-row" style={{ alignItems: "center" }}>
                <span className="nb-pill">{dec.hotel_time}</span>
                <span className={`nb-pill ${verificationBadgeClass(dec.verification)}`}>
                  <VerificationIcon status={dec.verification} />
                  {dec.verification}
                </span>
                <strong>
                  {dec.action_type.toUpperCase()} · {dec.target}
                </strong>
                <span className="nb-pill sky">{dec.reason_code}</span>
              </div>
              <div className="why-summary-text">{dec.why}</div>
              <details className="why-details">
                <summary>
                  <ChevronDown size={13} strokeWidth={2.5} />
                  Inspect
                </summary>
                <div style={{ marginTop: "4px" }}>{dec.verification_detail}</div>
                <pre>{JSON.stringify({ inputs: dec.inputs, rejected: dec.rejected }, null, 2)}</pre>
              </details>
            </div>
          ))
        )}
      </div>
    </section>
  );
}
