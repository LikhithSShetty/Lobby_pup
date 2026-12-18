# Architecture — Night Manager

## Core Design Principles
1. **Deterministic Decision Engine, Bounded NLU:** LLMs (`src/nlu/`) only convert unstructured comments, guest messages, and notices into validated Pydantic schemas (`CommentConstraints`, `MessageAnalysis`, `ConstraintDelta`). All assignment, housekeeping, maintenance, and policy enforcement logic is deterministic Python (`src/brain/`).
2. **Event-Sourced State + `/rooms` Grounding:** Because `/bookings` snapshots update only once per hotel hour, `WorldModelStore` (`src/core/store.py`) reconstructs live state from `/events` and reconciles physical occupancy/cleanliness against `/rooms` (`src/core/reconcile.py`).
3. **Read-After-Write Verification:** `ActionExecutor` (`src/exec/executor.py`) writes an intent record to the SQLite `idempotency` table before dispatching `POST` mutations, avoids blind retries on ambiguous `5xx` errors (`AmbiguousMutationError`), unlocks temporary `409`/`400` rejections safely, and verifies outcomes against `/rooms`.
4. **Adaptive Time Calibration:** `TimeCalibrator` (`src/core/clock.py`) measures property-time vs. wall-clock progression so SLA countdowns and NLU timeouts automatically adapt to `1x` real-time or accelerated simulation speeds.

## Directory Structure
- `src/api/`: Rate-limited async `HotelApiClient`, typed domain errors, Pydantic schemas, and read-only diagnostics.
- `src/core/`: `clock.py`, `constraints.py`, `store.py` (SQLite persistence & event deduplication), and `reconcile.py`.
- `src/brain/`: `validators.py` (G1–G9), `assign.py` (Hungarian solver), `clean.py` (EDF), `repair.py` (safety-first EDF), `replies.py`, and `notice.py`.
- `src/nlu/`: OpenAI-compatible `LlmClient` with `429` model rotation, deterministic `fallbacks.py`, and structured extractors.
- `src/exec/`: Idempotent `ActionExecutor` with read-after-write verification loop.
- `src/review/`: `ops_health.py` (SLA compliance metrics) and `report.py` (Markdown shift handover generator).
- `src/ui/`: FastAPI + SSE backend (`server.py`) serving the compiled React/TypeScript UI (`frontend/dist/`).
- `frontend/`: React 19 + strict TypeScript + Vite + Lucide Neo-Brutalist operations console.
- `sim/`: FastAPI mock PMS server (`mock_server.py`), adversarial scenario generator (`scenario_forge.py`), and deterministic event replay (`replay.py`).
- `tests/`: Unit, Hypothesis property, adversarial security/policy, and full-day soak tests.
