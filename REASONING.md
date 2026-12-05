# Reasoning

The main engineering decisions, with the reason and the evidence behind each. The full history is in git.

## Agent and model

| Decision | Reason | Evidence |
|---|---|---|
| Microsoft Agent Framework: `agent-framework-core` + `agent-framework-ollama`, not the `agent-framework` meta-package | Only the Ollama connector is needed; the meta-package pulls ~30 cloud integrations | Core 1.26.0 is GA; the connector is a pre-release, so it is pinned exactly and created in one place (`agent/client.py`) |
| Explicit dependency pins: `opentelemetry-api<1.46`, `anyio` declared, `httpx<1` | Core 1.26.0 fails to import with `opentelemetry-api` 1.46; `ollama` 0.6.5 imports `anyio` without declaring it; `pip --pre` resolves `httpx` 1.0.dev | Found by a clean install before implementation; runtime versions locked in `requirements.lock` |
| Default model `qwen3:4b-instruct`; `qwen3:1.7b` as the faster alternative | The `qwen3:4b` tag resolves to the *Thinking* variant, which ignores `think=false`, writes its reasoning into answers and is several times slower | Final evaluation: the 4B Instruct model meets every target; 1.7B misses deadline accuracy and tool selection |
| Context set explicitly to 8192 tokens, thinking off, temperature 0.1, fixed seed | Ollama's default context is too small for transcript + schema + tools; low temperature for repeatable extraction | `OLLAMA_NUM_CTX`, `LLM_TEMPERATURE`, `LLM_SEED` |
| The LLM handles language only; conflicts, free slots, date checks, summary figures and savings are plain code | Deterministic results that are testable without a model | Conflict detection 100% on labelled cases; all unit tests run without a model |
| Strict output schemas (`Literal` priority, `date` fields), validation retry with the error as feedback | Loose `str` fields produced values such as "Urgent" or "December 10" | 100% schema-valid outputs in the final evaluation |
| Tool parameters are flat (no optional `anyOf` types); `create_task.due_date` is required but may be empty | The small model skipped optional fields and dropped explicit due dates | Write-proposal accuracy 40% → 100% across the evaluation iterations |

## Human approval

| Decision | Reason | Evidence |
|---|---|---|
| Approval in two layers: write tools use `approval_mode="always_require"`; every request becomes a stored pending action | The framework alone pauses the tool, but the model then invented reasons for rejections; the guarantee must not depend on model behaviour | 0 unapproved changes in all tests and live evaluation runs |
| Only `actions.approve()` mutates data: it re-validates against the current state and executes atomically, once | A slot can become busy between proposal and approval; double clicks must not execute twice | Tests for re-validation, double approval, rejection, expiry and forged "I approved it" messages |
| Approve/reject never call the model; the decision reaches the model on the conversation's next turn | Approvals stay instant and work while the model is down | The tool body only reports the recorded outcome, so a write can never run twice |
| Undecided proposals expire when the user sends a new message | Keeps the framework's approval bookkeeping simple and the approval list current | `test_undecided_proposal_expires_on_next_message` |
| Deterministic guards around extraction: unsafe tasks (credential requests, bulk deletes) dropped, duplicates removed, implausible dates discarded, weekend deadlines moved to Friday, date lookup table in prompts | Measured weaknesses of small models are fixed in code, not only in prompts | The 4B model once extracted "Send my password"; after the guard, 0 injected tasks proposed |
| Image markup is removed from model output before display | An auto-loading image URL in a prompt-injected answer could leak data from the browser | Unit test `test_strip_images_removes_auto_loading_markup` |

## Data and deployment

| Decision | Reason | Evidence |
|---|---|---|
| SQLite through `sqlite3` with plain parameterized SQL; no ORM | Small fixed schema, single user; `schema.sql` is the single source of truth | Idempotent seeding at API start |
| Fixed demo date `APP_TODAY=2026-12-07` | Synthetic data, tests and evaluation stay reproducible on any real date | Empty value uses the real date |
| One image for API and UI; the UI talks only to the API | One place for validation and approval rules; simpler build | Image ≈ 845 MB, non-root; health checks use a small Python module (no curl) |
| Compose bundles Ollama by default; `compose.host-ollama.yml` reuses an existing instance | Self-contained for anyone cloning the repo; the override avoids a second model copy | The override uses host networking because a host Ollama on 127.0.0.1 is unreachable from a bridge network |
| All ports bind to 127.0.0.1 and are configurable; defaults 8600/8601, bundled Ollama on 11435 | No authentication, so local only; avoids clashing with an Ollama already on 11434 | `API_PORT`, `UI_PORT`, `OLLAMA_PORT` |
| Continuous delivery to GHCR only for `vX.Y.Z` tags, after `test` and `docker` pass; built-in `GITHUB_TOKEN` with `packages: write` in that job only | No extra secrets; branch pushes never publish; a tag that does not match the version in `pyproject.toml`, the API and `compose.yaml` fails before anything is pushed | Image tags `X.Y.Z`, `X.Y`, `latest`; `linux/amd64` because `requirements.lock` is resolved for x86_64 |
| CI without an LLM; live evaluation run locally, one run per scenario | Fast, deterministic CI; CPU inference is too slow for CI | Fake chat client drives the real framework tool-calling and approval code |
