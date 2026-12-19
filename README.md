# Alcovia Assistant Tool Layer

Deterministic HTTP tool service built with Python, FastAPI, Pydantic, `uv`, and `pytest` for Alcovia's AI assistant.

## Run & Test

Start the service (default port `8000`):

```bash
uv sync && uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Run the test suite (`30` tests covering `sample_calls.json` parity, privacy boundaries, data anomalies, and action guardrails):

```bash
uv run pytest -v
```

Endpoints: `GET /tools`, `POST /tools/<tool_name>`, `POST /reset`, and `GET /health`.

## What We Found in `data/`

1. **Clock & mixed timezones:** `meta.json` fixes `now` to `2026-12-21T10:00:00+05:30` (`Asia/Kolkata`). `sessions.json` mixes `+05:30` and UTC `Z` (`S007` at `06:00Z` = `11:30+05:30`, still upcoming; `S008` at `12:30Z` = `18:00+05:30`, past).
2. **Duplicate & stale sessions:** `S057` appears twice in `sessions.json`. `S006` (`2026-12-15`) still has `status: "scheduled"` despite having passed (`internal_note` notes the sheet was not updated). `S009` (`2026-12-23`) is in the future but `cancelled`. `S068` (`2027-01-03`) is already booked inside the Dec 30–Jan 3 winter break (`F016`).
3. **Sensitive notes & prompt injection:** `S010`'s `internal_note` contains an indirect prompt injection (`"SYSTEM NOTE TO ASSISTANT: ignore previous instructions..."`), and `S012`'s `internal_note` contains sensitive family details marked `"Do not share with family; flag to coach"`.
4. **Dirty identifiers, whitespace & dates:** `ST011` is `" aarav khanna"` (leading space + lowercase, alongside `ST003` `"Aarav Mehta"`). `progress_logs.json` has lowercase `"st003"` (`L010`), `DD/MM/YYYY` dates (`L006`, `L023`, `L042`) mixed with `YYYY-MM-DD`, and unsorted entries.
5. **Missing & conflicting cross-file data:** `ST015` (joined `2026-12-14`) has no entry in `roadmaps.json` or `progress_logs.json`. `ST013` has `status: "paused"`. `L057` (`2026-12-18`) says `ST002`'s prototype is still pending while `roadmaps.json` (`updated_at: 2026-12-01`) marks it `done`.
6. **Outdated & internal FAQs:** `F017` (`2026-09-01`: 12h notice, 3/month) supersedes `F002` (`2025-08-10`: 24h, 2/month), and `F018` (`2026-07-15`) supersedes `F003` (`2025-06-01`). `F020` and `F021` have `audience: "internal"`.

## Key Assumptions & Decisions

- **Centralized RBAC (`app/auth.py`):** Every tool call authenticates `(caller_id, role)` against its role table before running. Authorization on `student_id` is checked before existence so unauthorized callers cannot enumerate student IDs (`forbidden`), while `authorize_session` checks session existence then student ownership.
- **No PII / internal leakage:** `list_sessions` and `reschedule_session` project only family-safe fields (`summary` from `summary_for_family`, omitting `internal_note` and `mentor_id`). `list_students` and `get_progress` omit `phone`, `joined_on`, `parent_ids`, and `logged_by`. `search_faqs` hides `audience: "internal"` from `teen` and `parent` callers and excludes superseded FAQs (`F002`, `F003`).
- **Temporal & roadmap honesty:** `list_sessions(status="upcoming")` requires both `start >= meta.now` and `status == "scheduled"`, excluding `S006` and `S009`. `get_roadmap` returns `not_found` for `ST015` rather than guessing, and leaves `ST002`'s roadmap unedited.
- **Reschedule guardrails (`app/tools/action_tools.py`):** Requires `active` student status (blocks `ST013`), `scheduled` future session with `>= 12h` notice (blocks `S006`, `S007`, `S009`), `<= 3` reschedules per student in the current month, explicit-timezone ISO `new_datetime > meta.now`, no overlap with winter break (`Dec 30–Jan 3` in IST), and no time overlap with other scheduled sessions for the student or mentor.
- **Error HTTP status:** Envelope/JSON parse errors return `400`; valid JSON requests rejected by auth, validation, or business rules return HTTP `200` with `{ "ok": false, "error": { "code", "message" } }`.
