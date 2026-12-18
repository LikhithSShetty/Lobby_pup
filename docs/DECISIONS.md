# Architecture Decision Records (ADR)

## ADR-001: Deterministic Planners with Bounded LLM NLU
- **Decision:** Use `scipy.optimize.linear_sum_assignment` and Earliest-Deadline-First schedulers for all operational decisions; restrict LLM usage to structured JSON extraction (`temperature=0.0`) with deterministic rule-based fallbacks.
- **Rationale:** Guarantees hard policy compliance (G1–G9), eliminates prompt-injection control over PMS endpoints, and ensures sub-second deterministic operation if an external LLM degrades or hits rate limits.

## ADR-002: Hybrid Fast-Path + LLM Merge on Guest Messages
- **Decision:** Execute `fast_path_safety_and_refund` deterministically alongside LLM classification and take the union of `safety`/`refund` flags.
- **Rationale:** Prompt injections or model timeouts can never suppress `escalate=true` on safety emergencies or billing/refund disputes.

## ADR-003: Blocking Outbound Reply Policy Validator
- **Decision:** Route every outbound reply (AI-generated or manual) through `validate_reply` (`min_length=25`, `max_length=600`, anti-refund promise patterns, manager-review requirement, secret-leak guard). Rejected AI drafts automatically fall back to verified safe templates.
- **Rationale:** `/reply` is single-shot on the PMS; preventing malformed or policy-violating replies before transmission eliminates irreversible guest-communication errors.

## ADR-004: Read-After-Write Verification & Safe Retry Separation
- **Decision:** Never blindly retry non-idempotent `POST` calls after `5xx`/timeouts (`AmbiguousMutationError`). Verify `/rooms` state first; clear idempotency locks only for retryable `409` busy conflicts or `400` validation rejections on non-single-shot endpoints, and track `409`-rejected `(booking_id, room_id)` pairs so the assignment solver selects an alternate room immediately.
- **Rationale:** Prevents duplicate guest moves, stuck maintenance queues, and infinite retry loops on rejected destination rooms.

## ADR-005: Multi-Model Rotation & Spatial Column Expansion
- **Decision:** Rotate across configured OpenAI-compatible models automatically on `HTTP 429`, and expand vertical-column notices (`"above and below room X0Y"`) across all floors matching suffix `0Y`.
- **Rationale:** Preserves high-accuracy NLU under per-model daily quota limits and ensures multi-floor plumbing/safety incidents block and evacuate the full affected column.
