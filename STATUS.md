# Status

## Final state
Version 1.0.0 is complete: all features work through the API and the UI, every change to tasks or events
needs explicit approval, and the project runs with Docker Compose or natively.

| Part | Content | Status |
|---|---|---|
| Data | Synthetic company: 10 people, 22 emails, 6 transcripts, 25 events (3 labelled conflicts), 15 tasks | done |
| Services | Tasks, calendar and scheduling, approval lifecycle with audit log, daily summary, savings | done |
| Agent | Email and transcript extraction; assistant with 10 read tools and 5 approval-gated write tools | done |
| API and UI | FastAPI (24 endpoints), Streamlit (8 pages) | done |
| Quality | Unit and integration tests, CI, live evaluation | done |
| Deployment | Docker image, Compose with bundled Ollama, override for an existing Ollama | done |
| Delivery | GHCR image publishing on release tags `vX.Y.Z`, after all CI checks pass | done: `v1.0.0` released |

## How it was verified (2026-12-05)

### Tests
- **59 passed** with `pytest` (unit + integration, fake chat client, no model needed); `ruff` clean.
- **2 passed** with `pytest -m live` against `qwen3:4b-instruct`.

### Live evaluation
`qwen3:4b-instruct` meets every target; `qwen3:1.7b` misses deadline accuracy and tool selection.
Results and caveats: README → Evaluation; full reports in `eval/results/`.

### Docker
Compose with `compose.host-ollama.yml` against an existing Ollama:

| Check | Result |
|---|---|
| Build | ✅ Image ≈ 845 MB, non-root user, about 2.5 min |
| Start | ✅ `api` and `ui` healthy; database created and seeded; ≈ 50 MB RAM per container |
| End-to-end flow | ✅ Email analysis → proposal → approval; meeting summary with owners and decisions; chat proposal → approval → follow-up; conflicting event blocked (409) with three free alternatives; AI briefing |
| UI | ✅ All 8 pages render against the containerized API; approving from the UI works |
| Persistence | ✅ Approved data survives an `api` restart; seeding is not repeated |
| Logs | ✅ No email, transcript or chat content |
| Isolation | ✅ Only the project's image and volume were added; other containers, volumes and networks unchanged |

CI validates both Compose files, builds the image and smoke-tests the API container on every push.
The workflow passes `actionlint`; the release-version check was tested with a matching and a mismatching tag.

### Release v1.0.0
The first CI/CD run for tag `v1.0.0` passed all jobs (`test`, `docker`, `publish`) and published the image to
GHCR as `ghcr.io/falavi22/ai-workplace-assistant` (tags `1.0.0`, `1.0`, `latest`). The package is private.

## Open points
- The bundled-Ollama path (`docker compose up`, which downloads the 2.5 GB model) uses the same image and
  services as the verified path but is not run in CI because of the model download.
