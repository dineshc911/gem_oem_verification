# API contract (`/api/v1`) - full schema at `/docs` (Swagger) and `/openapi.json`

Errors: `{"error": {"code": "...", "message": "..."}}` (validation errors add `details`). Officer endpoints need headers
`X-Officer-Id` and `X-Officer-Token` (**demo-only** static tokens from `DEMO_OFFICERS`; not production identity management).

| Method | Path | Notes |
|---|---|---|
| GET | `/health` | mode, missing live credentials |
| GET | `/health/providers` | MCP (embedded/standalone) + which provider keys are configured; spends no credits |
| POST | `/applications` | body `{"form": {applicant, entities, holders, docs, profile, mca}}` (prototype form shape) -> 201 |
| GET | `/applications`, `/applications/{id}` | |
| POST | `/applications/{id}/documents` | multipart `files`; pdf/png/jpg/txt, <=10 MB, signature checked |
| POST | `/applications/{id}/verify` | 202 new run; 200 + `duplicate_request` if one is running or the `Idempotency-Key` repeats; 409 in LIVE without credentials |
| GET | `/applications/{id}/status` | state, mode, stage, duration |
| GET | `/applications/{id}/stream` | SSE; resume with `Last-Event-ID` or `?last_event_id=`; 22 event types (incl. `checks.completed`, `profile.scored`) + heartbeat |
| GET | `/applications/{id}/evidence?revision=` | evidence + field results, all revisions listed |
| GET | `/applications/{id}/ownership` | graph, effective ownership by path, incomplete totals, cycles |
| GET | `/applications/{id}/scorecard` | breakdown, rules, recommendation, metrics |
| GET | `/applications/{id}/manual-tasks?status=OPEN|ALL` | |
| POST | `/applications/{id}/manual-review` | **officer**; `CONFIRM_MATCH|CONFIRM_MISMATCH|RECORD_UNAVAILABLE|REQUEST_DOCUMENTS`, optional `overlay`, recalculates |
| POST | `/applications/{id}/recalculate` | **officer**; new immutable revision |
| POST | `/applications/{id}/decision` | **officer**; needs `reason` (>=5 chars) and the current `verification_run_id`; 409 `stale_run` / `stale_revision` / `already_decided` |
| GET | `/applications/{id}/audit` | append-only audit + decisions |
| GET | `/applications/{id}/export` | Excel (10 sheets) |
| GET | `/applications/{id}/profile?revision=` | four-section OEM profile trust score, flags, land-border view |
| GET | `/ui` | OEM verification screen (HTML) |
| GET | `/ui/config` | sections, agents, mode, demo cases, whether the registry is connected |
| POST | `/ui/verifications` | `{"entity_name", "gstin"}` or `{"demo_case_id"}`; creates an OEM application and starts a run (202) |
| GET | `/demo/cases` | |
| POST | `/demo/cases/{case_id}/run?wait=true` | always REPLAY (synthetic) |

Manual overlay examples: `{"person":"Vikram Shah","nationality":"India","proof":"passport"}`, `{"docs.annV": true}`.
Recommendation values: `RECOMMEND_APPROVAL | NEEDS_HUMAN_VERIFICATION | RECOMMEND_REJECTION`; `final_decision_status` is always `PENDING_HUMAN_REVIEW` until an officer decides.
