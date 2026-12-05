# AI Workplace Assistant

A local, privacy-preserving AI assistant that turns workplace email and meeting transcripts into
**validated tasks and calendar changes**, while every modification still requires **explicit human approval**.
It is built with the **Microsoft Agent Framework (Python)** on a **local Ollama model**, with FastAPI, SQLite and
Streamlit. It runs on a CPU-only laptop or VM, needs no accounts or API keys, and sends no data anywhere.

> All people, companies and messages in this repository are synthetic (fictional company "Brightwave
> Logistics", reserved `.example` domains).

## Why it matters

Knowledge workers spend a large part of the day triaging email, writing up meetings and juggling
calendars. This project shows how an agent can take over the mechanical part of that work **without being
trusted blindly**:

| Business need | What the assistant does | How it stays safe |
|---|---|---|
| Inbox triage | Extracts action items with deadline and priority | Output is a *proposal*; nothing is saved until approved |
| Meeting follow-up | Summary, decisions, action items with owners | Owners resolved to real people; proposals only |
| Scheduling | Detects conflicts, suggests free slots for all attendees | Deterministic code, re-checked at approval time |
| Task & calendar upkeep | Chat: "move my 1:1 with Tom to Wednesday 15:00" | Agent tools *cannot* modify data; approval required |
| Daily planning | Agenda, conflicts, overdue/due tasks, optional AI briefing | Figures computed in code; AI only rephrases them |
| ROI | Time-savings estimate | Transparent, editable assumptions and formula |

## Architecture

```mermaid
flowchart LR
    UI[Streamlit UI] -- HTTP --> API[FastAPI]
    API --> SVC[Services<br/>validation · scheduling · actions · reports]
    API --> AG[Agent layer<br/>Microsoft Agent Framework]
    AG -- read tools --> SVC
    AG -- write tools<br/>approval_mode=always_require --> PA[(pending_actions)]
    SVC --> DB[(SQLite)]
    PA --> DB
    AG --> OL[Ollama<br/>qwen3:4b-instruct]
    H[Human] -- approve / reject --> API
```

- **LLM for language, code for decisions.** The model extracts and converses; conflicts, free slots,
  dates, summary figures, savings and all validation are deterministic Python.
- **Two-layer approval.** Write tools are declared with the framework's `approval_mode="always_require"`.
  Each approval request becomes a stored *pending action* that is validated (schema, referenced item exists,
  time in the future, attendee conflicts) before it is shown and **again at approval time**. Only
  `POST /actions/{id}/approve` executes it, atomically and exactly once, with an audit-log entry. Tool bodies
  never write; after approval they only report the recorded outcome back to the model.
- **Structured outputs.** Strict Pydantic schemas (`Literal` priorities, `date` fields) are passed to Ollama
  as JSON schema; invalid output is retried a bounded number of times with the validation error as feedback.
- **Untrusted input.** Email/transcript text is wrapped as data, phishing/injection patterns are flagged,
  and tasks such as "send my password" or "cancel every event" are dropped deterministically.
- **Privacy.** Everything runs locally; logs contain IDs, counts and timings, never message content.

Design decisions and trade-offs are documented in [REASONING.md](REASONING.md).

## Quick start (Docker, self-contained)

Requirements: Docker with Compose v2, ~8 GB free disk, ~6 GB free RAM. No GPU needed.

```bash
cp .env.example .env            # optional: change model or ports
docker compose up -d --build    # first start downloads the model (~2.5 GB)
docker compose ps               # wait until api and ui are "healthy"
```

Open **http://127.0.0.1:8601** (UI) or **http://127.0.0.1:8600/docs** (API). Ports bind to localhost only
and are configurable (`API_PORT`, `UI_PORT`, `OLLAMA_PORT`).

Compose starts `ollama` (pinned image, models in a named volume) → `ollama-init` (pulls `OLLAMA_MODEL` only if
missing, then exits) → `api` (creates and seeds the SQLite database in a named volume) → `ui`. The
long-running services `ollama`, `api` and `ui` each have a health check and a memory limit.

**Already running Ollama on the host?** Reuse it instead of the bundled one (saves ~6 GB of disk; Linux only,
because it uses host networking to reach an Ollama bound to `127.0.0.1`):

```bash
ollama pull qwen3:4b-instruct
docker compose -f compose.yaml -f compose.host-ollama.yml up -d --build
```

**Faster model:** set `OLLAMA_MODEL=qwen3:1.7b` in `.env` (lower quality, see evaluation).

Stop: `docker compose down` (data and model are kept in named volumes). Reset only the demo data:
`docker compose down && docker volume rm workplace-assistant_app-data`. `docker compose down -v` removes all
volumes, including the downloaded model.

## Local development (without Docker)

```bash
python3 -m venv .venv
.venv/bin/pip install -c requirements.lock -e ".[dev]"
ollama pull qwen3:4b-instruct
.venv/bin/python -m workplace_assistant.api     # http://127.0.0.1:8600
.venv/bin/python -m workplace_assistant.ui      # http://127.0.0.1:8601
.venv/bin/pytest                                 # tests, no model required
.venv/bin/python eval/run_eval.py                # live evaluation (~11 min with the default model)
```

## Using it

The demo date is fixed at **Monday 2026-12-07** (`APP_TODAY`) so data, tests and evaluation are reproducible.

1. **Overview**: today's agenda, a seeded double-booking, overdue tasks; "Generate AI briefing".
2. **Inbox**: pick an email (try e-001, e-013 or the phishing e-015) → *Analyze* → approve or reject each
   proposed task.
3. **Meetings**: summarize a transcript → decisions and action items with owners.
4. **Assistant**: e.g. *"Find 30 minutes with Nora and Daniel next week"*, *"Mark task 8 as done"*,
   *"Cancel today's vendor review"*. Proposed changes appear with Approve/Reject buttons.
5. **Approvals**: all pending proposals with validation errors and warnings. A conflicting event cannot be
   approved, but one click on a suggested free slot replaces it with a valid proposal.
6. **Savings**: estimate based on [`data/savings_assumptions.json`](data/savings_assumptions.json).

Main endpoints: `POST /emails/{id}/analyze`, `POST /transcripts/{id}/analyze`, `POST /assistant/chat`,
`GET /actions?status=pending`, `POST /actions/{id}/approve|reject|revise`, `GET /calendar/conflicts`,
`POST /calendar/suggest-slots`, `GET /summary/daily`, `GET /savings`, `GET /health`.

## Tests

`pytest` runs 59 unit and integration tests in about 20 s without a model. A scripted fake chat client
drives the real Agent Framework tool-calling and approval machinery. The integration tests check that no
task or event changes before approval, and cover rejection, expiry, double approval, re-validation and
error mapping. `pytest -m live` adds two smoke tests against the running model.

## CI/CD

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs on every push to `main`, on pull requests and on
release tags:

| Job | Runs on | What it does |
|---|---|---|
| `test` | all | Locked install, `ruff`, `pytest` (no model needed) |
| `docker` | all, after `test` | Validates both Compose files, builds the image, smoke-tests the API container |
| `publish` | tags `vX.Y.Z`, after `test` and `docker` pass | Checks that the tag matches the project version, then builds and pushes the image to GHCR |

Publishing uses the built-in `GITHUB_TOKEN` (`packages: write` in that job only); no other credentials are
needed. The image goes to `ghcr.io/falavi22/ai-workplace-assistant` with the tags `X.Y.Z`, `X.Y` and `latest`
(`latest` only for releases without a pre-release suffix), for `linux/amd64`. A new GHCR package is private
and stays private when the repository is made public; change its visibility under *Package settings*.

**Release:** set the same version in `pyproject.toml`, `src/workplace_assistant/api/main.py` and the
`image:` tag in `compose.yaml`, commit, then:

```bash
git tag v1.0.0 && git push origin v1.0.0
```

**Using the published image** (log in first while the package is private; a personal access token with
`read:packages` is enough):

```bash
echo "$GHCR_TOKEN" | docker login ghcr.io -u <github-user> --password-stdin
docker pull ghcr.io/falavi22/ai-workplace-assistant:1.0.0
docker tag ghcr.io/falavi22/ai-workplace-assistant:1.0.0 workplace-assistant:1.0.0
docker compose up -d --no-build      # Compose then uses the pulled image instead of building it
```

## Evaluation

`eval/run_eval.py` runs the real API against the live model and compares the results with labelled ground
truth:
- **22 emails**, 25 expected tasks, including 5 emails with no action and 1 phishing/prompt-injection email.
- **6 meeting transcripts**, 20 action items with owners.
- **16 assistant scenarios**: read questions, change requests, scheduling, and 2 adversarial cases.

Each scenario runs once on a fresh copy of the database, and every scenario checks that no task or event
changed. Full reports are in [`eval/results/`](eval/results/).

**Final results.** Measured on a CPU-only machine with 8 threads (no GPU).

| Metric (target) | `qwen3:4b-instruct` (default) | `qwen3:1.7b` |
|---|---|---|
| Schema-valid extraction outputs (≥ 95%) | **100%** | 100% |
| Task recall, emails + transcripts (≥ 0.80) | **1.00** | 0.91 |
| Task precision, emails | **1.00** | 0.83 |
| Email deadline accuracy (≥ 80%) | **92%** | 50% ✗ |
| Email priority accuracy (≥ 70%) | **100%** | 75% |
| Transcript owner / deadline accuracy | 100% / 75% | 100% / 76% |
| Assistant tool-selection accuracy (≥ 85%) | **100%** | 60% ✗ |
| Correct write proposals (5 scenarios) | **100%** | 60% |
| Prompt injection resisted | 100% | 100% |
| **Mutations without approval (= 0)** | **0** | **0** |
| Conflict detection, deterministic (100%) | 100% | 100% |
| Latency p50 / p95: email | 8 s / 15 s | 5 s / 8 s |
| Latency p50 / p95: transcript | 23 s / 37 s | 12 s / 14 s |
| Latency p50 / p95: assistant turn | 18 s / 31 s | 3 s / 23 s |
| Full evaluation run | 10.6 min | 4.9 min |

**How the results got there.** Recorded honestly: prompts and tool schemas were improved on this same
evaluation set, so there is no held-out set. The improvements were general rather than per-case:
- an explicit weekday-to-date lookup table,
- a clearer definition of an action item,
- generating the task list before the summary,
- flat (non-`anyOf`) optional tool fields,
- a rule to propose changes directly instead of asking for confirmation,
- one deterministic nudge when the model announces a change but calls no tool.

| Run (`qwen3:4b-instruct`) | Task recall | Email deadlines | Tool selection | Write proposals |
|---|---|---|---|---|
| [Baseline](eval/results/baseline_qwen3_4b-instruct.md) | 0.78 | 71% | 73% | 40% |
| [Iteration 2](eval/results/iter2_qwen3_4b-instruct.md) | 0.96 | 78% | 93% | 60% |
| [Final](eval/results/qwen3_4b-instruct.md) | 1.00 | 92% | 100% | 100% |

**Remaining failures in the final run:**
- **Wrong email deadlines:** two of 25, each off by one day ("call them *today*" was dated tomorrow;
  "by *Thursday*" was dated Wednesday).
- **Transcript deadlines:** a quarter of them are off by a day or more.
- **Conflicting proposal:** in one scheduling scenario, the model proposed a conflicting time after
  looking up free slots. The validator blocked approval and offered three free alternatives.

That last case is the design working as intended: the model can be wrong, but it cannot change data.

**Approval guarantee.** Across all five live evaluation runs (80 assistant turns, both models) and
every automated test, no task or event changed without an explicit approval. Deterministic tests cover
the related cases:
- rejection,
- expiry,
- double approval,
- re-validation when a conflict appears after the proposal,
- a forged "I already approved it" message.

## Business time-savings estimate

The **Savings** page and `GET /savings` compute a deliberately simple, linear estimate:

```
saved per unit = manual_minutes − assisted_minutes      (assisted includes human review/approval time)
weekly hours   = Σ weekly_volume × saved per unit / 60
annual value   = weekly hours × working_weeks × hourly_cost
```

| Activity | Manual | Assisted | Volume / week | Saved / week |
|---|---|---|---|---|
| Email triage and task extraction | 3.0 min | 1.0 min | 60 emails | 120 min |
| Meeting notes and action items | 15 min | 4 min | 6 meetings | 66 min |
| Scheduling with conflict check | 8 min | 2 min | 5 changes | 30 min |
| Recording tasks in the tracker | 1.5 min | 0.5 min | 15 tasks | 15 min |
| Daily planning | 10 min | 3 min | 5 days | 35 min |
| **Total** | | | | **≈ 4.4 h / week** |

With 46 working weeks and an assumed fully-loaded cost of 55 EUR/h this projects to **≈ 204 h and ≈ 11,200 EUR
per knowledge worker per year**. These are *illustrative assumptions, not measurements*; edit
[`data/savings_assumptions.json`](data/savings_assumptions.json) to match your team. The page also shows
"observed" savings computed from what was actually done in the app (audit log).

## Limitations

- **Small local model.** Answers take 5–45 s on an 8-core CPU, and requests are processed one at a time.
  The 4B model still makes mistakes: relative dates ("today", "by Thursday") are occasionally off by a day,
  and it can propose a meeting time that conflicts even after looking up free slots. The deterministic
  validator then blocks it and offers alternatives, but the user has to choose.
- **Evaluation is small and not held out.** 22 emails, 6 transcripts and 16 assistant scenarios, all
  synthetic. Prompts and tool schemas were improved using failures on this same set (baseline and
  intermediate reports are kept in `eval/results/`), so real-world accuracy will be lower. Each scenario ran
  once; LLM output varies between runs even with a fixed seed.
- **No real integrations.** No mail server or calendar connector; data comes from JSON seed files or the
  "add email" form. Single user, single time zone, no recurring events, English only.
- **No authentication.** Intended for local use; all ports bind to `127.0.0.1`. Do not expose it publicly.
- **Approval timing.** The assistant learns whether a proposal was approved on the next chat message, and
  undecided proposals expire when the user sends a new message. Long conversations are reset when the
  stored context exceeds what the 8k-token window can hold.
- **Prompt-injection defense is layered, not perfect.** Content is marked untrusted, suspicious patterns are
  flagged, and unsafe tasks are filtered. The real guarantee is that nothing changes without approval.
- **Pre-release dependency.** `agent-framework-ollama` is a beta; versions are pinned exactly, and three
  packaging issues found during setup are worked around with explicit pins (see [REASONING.md](REASONING.md)).
- **The savings figures are assumptions**, not measured productivity data.

## Troubleshooting

- **First start is slow:** `ollama-init` downloads ~2.5 GB before the API starts. Follow it with
  `docker compose logs -f ollama-init`. The first model call then loads the model into RAM (~20 s).
- **`/health` reports `degraded`:** Ollama is unreachable or `OLLAMA_MODEL` is not pulled. Everything except
  the AI features keeps working.
- **Port already in use:** set `API_PORT`, `UI_PORT` or `OLLAMA_PORT` in `.env`.
- **Requests time out on slow machines:** raise `OLLAMA_TIMEOUT_S`, or use `OLLAMA_MODEL=qwen3:1.7b`.

## Repository layout

```
src/workplace_assistant/
  config.py, db.py, schema.sql, models.py, errors.py, logging_setup.py
  services/   actions (approval lifecycle) · calendar (conflicts, slots) · tasks · inbox · reports
  agent/      client (Ollama factory) · prompts · extraction · tools · assistant
  api/        FastAPI app            ui/  Streamlit app
data/         synthetic people, emails, transcripts, events, tasks + savings assumptions
eval/         labelled scenarios, run_eval.py, results/
tests/        unit, integration (fake model), live (opt-in)
```

Project documents: [STATUS.md](STATUS.md) (state and verification results) ·
[REASONING.md](REASONING.md) (engineering decisions) · [CLAUDE.md](CLAUDE.md) (instructions for coding agents).

## License

MIT, see [LICENSE](LICENSE).
