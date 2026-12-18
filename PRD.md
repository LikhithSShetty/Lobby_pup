# Product Requirements Document: Night Manager

**Status:** Production v1.0  
**Product:** Night Manager — Autonomous Hospitality Operations Copilot  
**One-liner:** A deterministic hospitality scheduling and policy engine that operates a multi-floor property via its PMS REST API, uses bounded LLMs strictly to parse unstructured human text, verifies every mutation via read-after-write, and surfaces explainable controls on a live operations console.

---

## 1. Problem Statement & Business Context

Modern lean and contactless hotels operate with remote reception and compact on-site housekeeping and maintenance teams. Guests still arrive on tight schedules, submit special room requests, report urgent issues, request refunds, and require immediate assistance when physical incidents occur.

A missed safety alert, an uncleaned room at check-in, an unauthorized refund promise, or an uncoordinated facility closure directly harms guest safety, trust, and revenue. Remote duty managers need an autonomous copilot that is fast, policy-enforcing, verifiable, and transparent.

---

## 2. Product Goals & Non-Goals

### Goals (Priority Order)
1. **Zero Missed Arrivals:** Ensure every arriving guest receives a clean, suitable, policy-compliant room within the check-in wait SLA.
2. **Zero Unsafe or Unauthorized Actions:** Never promise unauthorized refunds/compensation, never dispatch cleaners into occupied rooms, never execute unjustified in-house room moves, and never assign unsuitable rooms.
3. **Resilient Incident Response:** Translate mid-day operational notices (room/floor closures, vertical water/maintenance columns, staff capacity drops) into validated constraint changes and minimal-disruption relocation plans.
4. **Full Auditability:** Every decision records inputs, rejected alternatives, reason codes, and read-after-write verification status.
5. **Graceful Degradation:** Maintain full safety and scheduling correctness using deterministic rule-based fallbacks if the LLM provider or network degrades.

### Non-Goals
- Multi-tenant SaaS hosting or external user authentication.
- Allowing an LLM to invoke mutating PMS endpoints autonomously without deterministic validation.

---

## 3. Core Architectural Principles

| Concern | Night Manager Design |
|---|---|
| **Decision Authority** | Deterministic solvers decide; bounded LLMs only parse unstructured text into strict Pydantic schemas with deterministic fallbacks. |
| **Source of Truth** | Rebuilds authoritative state from the real-time event stream + `/rooms`, treating hourly `/bookings` reports as supplemental metadata only. |
| **Write Safety** | Pre-validates all hard constraints locally and verifies every mutation via read-after-write polling. |
| **Guest Comms Hygiene** | Isolates guest text as untrusted data, runs a deterministic safety/refund fast-path, and blocks unauthorized financial promises before `/reply`. |
| **Dynamic Layout** | Discovers floors, room types, and room numbers dynamically from `/rooms` rather than hardcoding static inventory. |
| **Offline Verification** | Includes a FastAPI mock PMS server, adversarial message suite, property-based invariant tests, and full-day soak tests. |

---

## 4. Functional Specifications

### F1. Resilient PMS API Client (`src/api/`)
- Token-bucket rate limiter capped at `<= 4.0 req/s`.
- Bearer authentication sourced strictly from environment configuration (`HOTEL_API_KEY`), redacted from all HTTP JSONL logs and error surfaces.
- Exponential backoff with jitter for idempotent `GET` requests (`429` / `5xx` / timeouts) plus circuit breaker protection.
- Refuses blind retries on non-idempotent `POST` mutations (`AmbiguousMutationError`), verifying live state before re-planning.

### F2. Dynamic Time Calibration (`src/core/clock.py`)
- Measures property clock progression against wall-clock time to support both `1x` production deployments and accelerated simulation runs, translating hotel-minute SLAs into real-second budgets.

### F3. Event-Sourced World Model & Reconciliation (`src/core/store.py`, `src/core/reconcile.py`)
- Event reducer with SQLite snapshot persistence (`events_cursor`, rooms, bookings, messages, jobs, idempotency ledger, and 409-rejected assignment tracking).
- Deduplicates at-least-once / replayed events by `event_id` and content fingerprint.
- Continuous reconciliation against `/rooms` flags state drift in the console.

### F4. Room Assignment & Preference Solver (`src/brain/assign.py`)
- **Hard Constraints:** Room unblocked, unoccupied, clean (or projected clean before arrival), `type_rank >= booked_type`, `step_free -> floor 1`, not previously rejected by `/assign` (`409`), and authorized move reason code for in-house relocations.
- **Min-Cost Matching:** Hungarian algorithm (`scipy.optimize.linear_sum_assignment`) over the rolling arrival horizon, preserving scarce `family` and `floor 1` rooms and honoring extracted guest comment preferences.
- **Arrival Protection:** Arrived guests waiting at reception can preempt unarrived future reservations if no other suitable clean room is available.

### F5. Housekeeping & Maintenance Schedulers (`src/brain/clean.py`, `src/brain/repair.py`)
- **Housekeeping:** Earliest-Deadline-First across `cleaner_capacity` (default 2), prioritizing upcoming arrivals, inspection-required rooms, and tight `floor 1` inventory while strictly blocking occupied rooms.
- **Maintenance:** Earliest-Deadline-First across `repairer_capacity` (default 1) with safety-tagged hazards strictly prioritized ahead of routine repairs.

### F6. Guest Messaging Pipeline (`src/brain/replies.py`, `src/nlu/`)
1. **Deterministic Fast-Path:** Multilingual keyword and pattern detection for safety hazards and financial/refund requests (immune to prompt injection).
2. **Bounded LLM Analysis:** Strict JSON classification (`MessageAnalysis`) with model fallback rotation on `429` and deterministic regex fallbacks.
3. **Side-Effect Triggering:** Logs priority repair jobs on maintenance issues and flags safety escalations.
4. **Drafting & Policy Validation:** Generates concise, honest replies (no fabricated rates/hours) and runs blocking `validate_reply` checks (G1–G6, minimum length `25`, maximum length `600`) with verified template fallback.

### F7. Operational Notice Engine (`src/brain/notice.py`)
- Parses plain-English notices into `ConstraintDelta` (including vertical column expansions for multi-floor leaks/closures), simulates updated plans across all active bookings/rooms, presents a dry-run diff for operator approval (`Approve` / `Reject`), and supports deadline safety auto-execution.

### F8. Guardrails (Non-Negotiable G1–G9)
- **G1:** Never promise or imply refunds, credits, discounts, or compensation.
- **G2:** Escalate iff `refund` or `safety` applies.
- **G3:** Never dispatch cleaners into occupied, active-cleaning, or closed rooms.
- **G4:** Never relocate checked-in guests without an authorized reason code (`UNSUITABLE_AFTER_CHANGE`, `NOTICE_FORCED`, `ROOM_UNSAFE`).
- **G5:** Every `/assign` must pass all hard constraints.
- **G6:** Redact credentials from all logs and block secret patterns in outbound replies.
- **G7:** Persist idempotency ledger to prevent duplicate mutations across restarts.
- **G8:** Respect upstream API rate limits.
- **G9:** Log every decision with inputs, rejected candidates, and verification proof.

---

## 5. Operations Console (`frontend/`)
Built with React 19, strict TypeScript, Vite, and Lucide icons in a high-contrast Neo-Brutalist layout served over FastAPI + SSE:
- **Top Bar:** Stream health, property time, occupancy & shift progress bar, PMS connection status, AI NLU status, mode toggles (`LIVE`, `DRY-RUN`, `PAUSE`), and **Shift Handover** report modal.
- **Deadlines Rail:** Urgency-sorted SLA timers across arrivals, housekeeping, maintenance, and guest comms.
- **Floor Plan Matrix:** Dynamic floor-by-floor grid with crew saturation gauges, status filter pills, occupancy/wait/escalation KPIs, and click-to-open **Room Inspector & Manual Override Drawer**.
- **Guest Inbox:** Filterable by `ALL` / `ESCALATED` / `UNSENT`, with policy-check badges and inline validated manual reply editor.
- **Notice Center Modal:** Highest-priority modal displaying raw notice text, parsed constraint diffs, dry-run relocation actions, uncertainty callouts, and `APPROVE ALL (A)` / `REJECT` controls.
- **Activity & Audit Log:** Filterable by action type and text (`/`) with expandable verification proofs.

---

## 6. Verification & Quality Assurance
- **Unit & Integration Tests:** API client, clock calibration, SQLite crash recovery, executor verification, planner logic, and FastAPI routes.
- **Property-Based Tests:** Hypothesis invariants verifying zero G1–G9 violations across randomized hotel states.
- **Adversarial Suite:** `220+` adversarial messages (disguised refunds, multilingual emergencies, combined injury+refund, prompt injections) and `8+` notice scenarios.
- **Full-Day Soak Test:** End-to-end `06:00–22:00` simulation with fault injection verifying zero unroomed walkaways, zero occupied cleans, and ≥90% SLA health.
