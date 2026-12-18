# Night Manager — Autonomous Hospitality Operations Copilot

**Night Manager** is an autonomous front-desk and operations copilot for lean and remote-reception hotels. It continuously synchronizes room inventory, guest arrivals, housekeeping, maintenance dispatches, and guest messaging over a PMS REST API—combining deterministic constraint optimization with bounded LLM natural-language understanding and read-after-write verification.

---

## Key Capabilities

- **Deterministic Room Assignment (`src/brain/assign.py`):** Min-cost bipartite matching (`scipy.optimize.linear_sum_assignment`) across arriving guests and clean/projected-clean rooms, honoring `step-free` floor-1 requirements, room-type rank, and guest comment preferences while preserving scarce `family` and ground-floor inventory.
- **Housekeeping & Maintenance Scheduling (`src/brain/clean.py`, `src/brain/repair.py`):** Earliest-Deadline-First scheduling across configurable cleaner and repairer crews, enforcing safety priority for urgent hazards and blocking housekeeping dispatch into occupied rooms.
- **Policy-Guarded Guest Messaging (`src/brain/replies.py`, `src/nlu/`):** Multilingual safety fast-path + structured LLM classification + blocking reply policy validator that prevents unauthorized financial/refund promises and ensures immediate escalation on safety or billing issues, with deterministic rule-based fallbacks.
- **Incident & Constraint Engine (`src/brain/notice.py`, `src/core/constraints.py`):** Parses operational notices (room/floor closures, vertical water/maintenance columns, staff capacity changes) into structured `ConstraintDelta` previews with dry-run relocation plans for operator approval and deadline safety automation.
- **Read-After-Write Verification (`src/exec/executor.py`):** Persists an SQLite idempotency ledger and state cursor (`src/core/store.py`) and re-reads `/rooms` after mutations to verify every action landed (`CONFIRMED` / `UNCONFIRMED` / `MISMATCH`).
- **Live Operations Console (`frontend/`, `src/ui/server.py`):** Neo-Brutalist React + TypeScript dashboard streaming live state over Server-Sent Events (SSE) with real-time SLA deadlines, interactive 4×5 floor plan with manual room controls, policy-checked guest inbox, incident notice center, searchable activity & audit log, and shift handover report export.

---

## Architecture Overview

```
PMS API (/status, /rooms, /bookings, /events)
        │
        ▼ (Token-bucket rate limiter, circuit breaker, credential-redacted JSONL logs)
WorldModelStore (Event-sourced reducer + SQLite snapshot + /rooms reconciler)
        │
        ├──► TimeCalibrator (Property clock to wall-clock SLA budget converter)
        ├──► Bounded NLU (OpenAI-compatible JSON extraction + deterministic fallbacks)
        │
        ▼
Deterministic Planners & Guardrails (G1–G9)
  ├── assign.py   (Hungarian min-cost matching + preemptive arrival protection)
  ├── clean.py    (EDF housekeeping scheduler; occupied-room lockouts)
  ├── repair.py   (Safety-first EDF repair dispatcher)
  ├── replies.py  (Safety fast-path + blocking anti-refund policy validator)
  └── notice.py   (Incident parser -> ConstraintDelta -> dry-run plan + approval)
        │
        ▼
ActionExecutor (Idempotency ledger + read-after-write verification loop)
        │
        ▼
Operations Dashboard (FastAPI + SSE + React/TypeScript UI at http://127.0.0.1:8080)
```

---

## Quick Start

### 1. Create an Isolated Python 3.12 Environment
```powershell
uv venv .venv --python 3.12
uv sync
```

### 2. Configure Environment Variables
Copy `.env.example` to `.env` (`.env` is gitignored and must never be committed):
```powershell
Copy-Item .env.example .env
```
Set `HOTEL_API_BASE`, `HOTEL_API_KEY`, `LLM_BASE_URL`, `LLM_API_KEY`, and `LLM_MODEL` in `.env`. Operational weights, horizons, and safety keywords live in [rules.yaml](file:///c:/THE%20FILE%20OF%20FILES/Programing%20files/Code%20files/Nighty_hotel/rules.yaml) and hot-reload without restart.

### 3. Build the Frontend Bundle
```powershell
cd frontend
npm install
npm run build
cd ..
```

### 4. Run Verification Checks
```powershell
.venv\Scripts\ruff.exe check src sim tests
.venv\Scripts\mypy.exe src sim
.venv\Scripts\pytest.exe -v
```

### 5. Run Night Manager
- **Local Simulation Mode (built-in mock PMS):**
  ```powershell
  .venv\Scripts\python.exe -m src.main --mock --port 8080
  ```
- **Live PMS Mode:**
  ```powershell
  .venv\Scripts\python.exe -m src.main --port 8080
  ```
  *(Pass `--dry-run` to evaluate plans without executing mutating PMS calls.)*

Open **http://127.0.0.1:8080** in your browser.
