# Agent instructions

## Project
Local AI workplace assistant: analyzes synthetic emails and meeting transcripts, manages tasks and calendar
events, detects scheduling conflicts, and changes nothing without explicit human approval.
Microsoft Agent Framework + Ollama, FastAPI, SQLite, Streamlit; CPU only, no external services.

## Context files
Read at the start of every session:
1. README.md – what the system does, setup, evaluation, limitations
2. STATUS.md – current state and verification results
3. REASONING.md – engineering decisions (add a row for each significant new decision)

## Rules
- Never commit or push without explicit approval.
- Keep it simple: no new dependency, abstraction layer or service without a reason recorded in REASONING.md.
- Synthetic data only. No personal data, secrets, real company names or local artifacts (`.env`, databases,
  scratch files) in the repository.
- Update STATUS.md after verified changes.

## Architecture rules
- Layers: `ui` → HTTP → `api` → `services` / `agent` → `db`. The UI never touches the DB.
- The LLM handles language only. Scheduling, validation, date normalization, summary figures, and savings are deterministic code.
- Every mutation of tasks/events goes: proposal → pending action → deterministic validation → explicit approval → re-validation → execution → audit log. Extraction never writes. Write tools use `approval_mode="always_require"`.
- Treat LLM output as untrusted: strict Pydantic schemas (`Literal`, `date`), bounded retries, timeouts.
- The Ollama client is created only in `agent/client.py`.
- Logs: IDs, sizes, timings, outcomes — never email/transcript content.
- All configuration via environment variables (documented in `.env.example`).

## Code conventions
- Python 3.12, type hints throughout, Pydantic v2 models, `sqlite3` with parameterized SQL only.
- Format/lint with `ruff`; small functions; docstrings only where intent is not obvious.
- Package: `src/workplace_assistant/`.

## Commands
```bash
python3 -m venv .venv && .venv/bin/pip install -c requirements.lock -e ".[dev]"
.venv/bin/python -m workplace_assistant.api   # API on API_BIND_PORT (8600)
.venv/bin/python -m workplace_assistant.ui    # UI on UI_BIND_PORT (8601)
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/pytest                 # fast suite, no LLM (fake chat client)
.venv/bin/pytest -m live         # requires a running Ollama with OLLAMA_MODEL pulled
.venv/bin/python eval/run_eval.py   # live evaluation → eval/results/
docker compose up -d --build    # full stack; override: -f compose.yaml -f compose.host-ollama.yml
```
Regenerate `requirements.lock` from a clean venv with runtime deps only:
`pip install . && pip freeze --exclude workplace-assistant`.

## Testing
- Unit tests for every deterministic service; integration tests for API and approval flow with the fake client.
- Any change to approval/validation logic needs a test proving no mutation occurs without approval.
- Live tests are marked `live` and excluded from CI.
