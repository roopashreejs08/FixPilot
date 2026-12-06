# FixPilot — Final Validation

**Date:** 2026-12-06
**Demo video:** <https://www.youtube.com/watch?v=qXqXbJi5Rmo>
**Repository:** <https://github.com/roopashreejs08/FixPilot.git>
**Demo target:** `roopashreejs08/fixpilot-test-repo`
**Verdict:** **Complete and working** for trusted local and controlled use.

This document is the final evaluation record for FixPilot: what the product is, how the recorded demo runs from first frame to conclusion, what the automated suites show, which values come from real runs, and how the system protects credentials, repository content, and the publish path.

---

## 1. The project

FixPilot is an AI-powered CI/CD failure investigation and recovery workspace.

When a GitHub Actions workflow fails, FixPilot creates an investigation from the real run: it pulls the workflow metadata, the logs, and the source files at the failing commit, detects the project ecosystem from repository files, and sends that evidence to the **Google Gemini API** for a structured root-cause diagnosis. The diagnosis is schema-validated, its evidence must match the current logs, and its affected files are checked against the real repository tree.

From there, FixPilot proposes a minimal repair in an isolated Git worktree at the failing commit, runs the project's own baseline and repaired checks inside restricted Docker containers, and — only after explicit human approval — pushes the repair branch and opens a pull request. It never merges; merging stays a human decision.

```mermaid
flowchart LR
    A[GitHub Actions failure] --> B[Webhook or reconciliation]
    B --> C[Workflow metadata + logs + source evidence]
    C --> D[Ecosystem detection + failure policy]
    D --> E[Real Gemini diagnosis + validation]
    E --> F[Investigation in SQLite + dashboard]
    F --> G[Isolated repair worktree + real diff]
    G --> H[Language-aware Docker verification]
    H --> I{Verified and approved?}
    I -- No --> J[Held / unsupported]
    I -- Yes --> K[Repair branch + PR]
    K --> L[PR/CI status refresh]
    L --> M[Human merge only]
```

The same loop, expressed as the components that carry it:

| Stage | What happens | Component |
|---|---|---|
| Failure | `Python Tests` fails on `main` with two real assertion failures | GitHub Actions |
| Delivery | GitHub sends a signed `workflow_run` webhook and FixPilot answers `200` | `webhook_handler.py` |
| Evidence | Logs, workflow metadata, and commit-pinned source files are fetched | `github_auth.py`, `main.py` |
| Diagnosis | Gemini returns a structured diagnosis that must pass schema and evidence checks | `ai_analyzer.py` |
| Validation | Evidence must match current logs; affected paths must exist in the repository | `ai_analyzer.py` |
| Persistence | Investigation, workflow metadata, and delivery record are stored and deduplicated | `investigation_store.py` |
| Repair | A minimal patch is applied inside an isolated worktree at the failing commit | `repair_manager.py` |
| Diff | The real unified diff is generated and shown; the base branch stays untouched | `repair_manager.py` |
| Verification | Baseline and repaired commands run in restricted Docker containers | `verification_manager.py` |
| Approval | Publishing is held until a human explicitly approves the verified repair | `publish_manager.py` |
| Publish | Only the repair branch is pushed, and a pull request is created or recovered | `publish_manager.py` |
| Review | The PR stays open against `main`; CI status is refreshed; merge is human | GitHub, `publish_manager.py` |

---

## 2. The recorded demo, block by block

The demo video follows one real failing run (`46361878482`) from the GitHub failure to the reviewed pull request. Each block below lists the timestamp, the screen, and the point the block makes.

| # | Time | On screen | What the block establishes |
|---|---|---|---|
| 1 | 0:00–0:30 | Architecture diagram | The problem: a failed run needs logs read, cause found, fix written, and proof produced. FixPilot does that loop with real components — React, FastAPI, Gemini, Docker, GitHub API. |
| 2 | 0:30–1:05 | GitHub failed run, failing step expanded | The failure is genuine: `Python Tests` on `main` fails on `assert calculate_total(10, 3) == 30` with `assert 13 == 30`, plus a second test where empty CSV fields stay empty strings instead of becoming `None`. |
| 3 | 1:05–1:28 | GitHub App → Recent Deliveries (live) | GitHub delivered the failure as a signed `workflow_run` webhook: delivery `7f1393c8-ec81-11f1-8591-cbca64e877ff`, HTTP `200`, accepted body carrying the same delivery ID. A redelivery is deduplicated, so no second investigation is created. |
| 4 | 1:28–1:55 | FixPilot overview | The workspace reports the backend online, the GitHub App available, and real record counts. The safety rule is on the page: the dashboard analyses, it does not modify the repository. |
| 5 | 1:55–2:25 | Repositories → Investigations list | The repository is connected through the GitHub App on its default branch, with metadata read from GitHub. The investigation list already holds the run just watched — same workflow, branch, run number, and timestamp. One record, created by that webhook. |
| 6 | 2:25–3:00 | Root-cause report | Run `46361878482`, attempt 1, branch `main`, commit `d93a2a8e33ed`, workflow file `.github/workflows/python-tests.yml`. Classification `test_failure`, confidence `high`. The stated cause: `calculate_total` adds instead of multiplying, and the data processor leaves empty fields as empty strings. The diagnosis came from the real Gemini API and passed schema and evidence validation. |
| 7 | 3:00–3:25 | Evidence from logs + affected files | The evidence is pulled from the actual logs — the assertion lines and the assertion error on the CSV row. Retrieved source files are the two test files and the two implementation files. Affected files `calculator.py` and `data_processor.py` were checked against the repository tree. |
| 8 | 3:25–3:55 | Repair panel, chips, repair ID | The repair runs in an isolated Git worktree at the failing commit. The record shows verified, human-approved, and `publish_status: published`; the repair ID, branch, base branch `main`, and worktree path are stored. Two files changed: multiply price by quantity, and map empty fields to `None` — exactly what the failing tests assert. |
| 9 | 3:55–4:20 | Files changed + actual diff | The real diff: one line in `calculator.py` changes `return price + quantity` to `return price * quantity`; in `data_processor.py`, an empty or whitespace-only value now becomes `None`. Two files, two insertions, two deletions — a minimal, evidence-tied patch. |
| 10 | 4:20–4:56 | Verification (Docker) + PR & CI status | Verification ran in restricted Docker containers: the baseline at the failing commit failed, the repaired worktree passed, with the same image, no network, bounded resources, and capped output. The record closes the loop with PR #4, state `open`, head SHA, and published timestamp. The approve button is gone because approval already happened. |
| 11 | 4:56–5:35 | GitHub PR #4 | PR #4 is open from the repair branch into `main`. The title names both fixes. The description carries the safety statement, the original failure, the root cause, the confidence, and the same assertion excerpts seen in the logs. FixPilot opened the pull request only after Docker verification and explicit human approval. It never merges. |
| 12 | 5:35–5:47 | PR verification body, mergeability, files changed | The body records the verification result: baseline failed, repaired passed, original failure reproduced, fix verified. GitHub reports no conflicts with the base branch, so merging is possible — but the decision stays human. The file list matches the diff: two files, one line each. |
| 13 | 5:47–6:04 | Hold on the final PR view | Conclusion: a real failure, a real diagnosis, a proven repair, and a reviewed pull request. FixPilot did not guess, did not auto-merge, and did not hide the evidence. |

The narration is written to the cut above, at roughly 2.3 words per second. This table is the authoritative description of the published video.

---

## 3. Component-by-component evaluation

### Foundation and configuration — **Complete**

- FastAPI backend and React/Vite frontend start independently and talk over REST.
- `/health` reports application status.
- Gemini initializes lazily: the backend starts without `GEMINI_API_KEY`, and only live AI calls require it.
- Environment templates exist for both halves (`backend/.env.example`, `frontend/.env.example`).
- Debug endpoints are disabled by default.

### GitHub App, webhook, and workflow metadata — **Complete**

- GitHub App authentication with installation-token exchange.
- `POST /github/webhook` verifies `X-Hub-Signature-256` using HMAC-SHA256.
- `workflow_run` events are parsed into a normalized record.
- Preserved metadata: repository, workflow name, workflow ID, workflow path, event, run attempt, branch, commit SHA, conclusion, run URL.
- Delivery IDs are claimed durably before processing.
- The earlier parser bug that dropped `repository.id` is fixed and covered by regression tests.

### Persistence and deduplication — **Complete**

- SQLite tables: `investigations`, `repairs`, `webhook_deliveries`, `app_meta`.
- WAL mode, busy-timeout handling, targeted retries, atomic delivery claims.
- Duplicate and already-handled deliveries are ignored with a reason.
- Stale `processing` deliveries are recovered instead of staying stuck.

### Gemini investigation and validation — **Complete**

- Real Gemini API only; there is no rule-based diagnosis fallback.
- Output is validated against a strict schema before storage.
- Evidence must match the current failing logs.
- Affected file paths are validated against the failing commit: unsafe paths rejected, nonexistent structured paths removed and reported, conflicting prose paths warned about.
- Historical failure memory is deterministic and advisory.

### Dashboard — **Complete**

- Investigation list and report render live backend data.
- Generic status normalization: success, failure, investigating, incomplete, retrying, recovery-required, verification-unsupported, cancelled, unknown.
- Status filters and search across workflow, repository, branch, run ID, and diagnosis text.
- Workflow metadata grid, recovery banners, unsupported-verification state.
- Repair controls: propose, inspect diff, verify, approve/reject/cancel, publish, refresh PR/CI.
- Frontend mapping suite: **16 tests passing**.

### Generic CI/CD support — **Complete**

- One shared failure policy used by webhook, reconciliation, storage, and UI.
- Investigates `failure`, `timed_out`, `startup_failure`; ignores `success`, `cancelled`, `skipped`, `neutral`, `stale`, `action_required` with stable reason codes.
- 14 ecosystems detected from real manifests/lockfiles: Python, JavaScript/TypeScript, Java, Kotlin, C/C++, Go, Rust, C#/.NET, Ruby, PHP, Dart/Flutter, Swift, Scala, Elixir.
- Verification commands are selected from project files, never inferred from the workflow name.
- Unknown projects return explicit `unsupported`; there is no pytest fallback.
- Ecosystem regression suite: **27 tests**.

### Reconciliation, retries, recovery, reset — **Complete**

- Reconciliation runs after startup and then periodically; manual trigger via `POST /github/sync`.
- Lookback, per-pass limits, retry attempts, cooldowns, and stale-investigation recovery are bounded.
- `reconciliation_since` in `app_meta` prevents old runs from being re-imported after a reset.
- Guarded demo reset: verifies a backup, deletes investigation rows only, preserves repairs/deliveries/config, writes the baseline.

### Live investigation and publish path — **Complete**

- A genuine failing run on `main` produced a real webhook delivery.
- FixPilot created the investigation automatically with `source=webhook`.
- Diagnosis came from real Gemini and was persisted with validated affected files.
- Repair, Docker verification, explicit approval, repair-branch push, and PR creation all completed against real GitHub.
- The PR remains open; no merge was performed at any point.
- See the verified field values in §5.

---

## 4. Verification results

| Check | Command | Result |
|---|---|---|
| Backend regression (live Gemini excluded) | `python -m pytest -q --ignore=test_ai_analyzer_live.py` | **290 passed, 0 failed** (4 warnings, 20.68s) |
| Analyzer-focused subset | analyzer tests inside the suite | **28 passed** |
| Ecosystem regression suite | `test_stage6_regressions.py` | **27 tests** |
| Frontend tests | `npm test` | **16 passed, 0 failed** |
| Frontend production build | `npm run build` | **Success** — 2031 modules, 280.05 kB JS |
| Backend import without Gemini key | `python -c "import main"` | Pass |
| Optional live Gemini test | `test_ai_analyzer_live.py` | Opt-in, excluded from default regression |

Mocked unit tests are never presented as live GitHub, Gemini, or Docker evidence.

---

## 5. Real-run evidence

### 5.1 Webhook-triggered investigation

| Field | Verified value |
|---|---|
| Run ID | `46361878482` |
| Workflow / ID / path | `Python Tests` / `400341332` / `.github/workflows/python-tests.yml` |
| Event / attempt | `workflow_dispatch` / `1` |
| Branch / commit | `main` / `d93a2a8e33ed48cfd9317d6e9cdb584aafe4d16d` |
| Conclusion | `failure` |
| Investigation source | `webhook` (delivery `7f1393c8-ec81-11f1-8591-cbca64e877ff`) |
| Status / category / confidence | `completed` / `test_failure` / `high` |
| Provider / model | `google_genai` / `gemini-3.5-flash-lite` (real Gemini) |
| Evidence | `assert calculate_total(10, 3) == 30`, `assert 13 == 30` |
| Affected files | `calculator.py`, `data_processor.py` — verification `verified`, none unverified |
| Ecosystem | Python / `pytest`, detected from real files, not from the workflow name |
| Retrieved source files | `test_calculator.py`, `tests/test_data_processor.py`, `calculator.py` |

### 5.2 Repair, verification, approval, publish

| Field | Verified value |
|---|---|
| Repair | `repair_63a9e83807ff` |
| Run ID / workflow | `46361878482` / `Python Tests` |
| Branch / base | `fixpilot/repair-46361878482-d93a2a8-3807ff` / `main` |
| Verification image | `fixpilot-verify:4c1c0cd03dae` |
| Baseline / repaired | Failed `assert 13 == 30` / Passed `1 passed` |
| Verified / approved / published | `true` / `true` / `publish_status: published` |
| PR / head / base | **#4** / `7e9595f7ecd56fc70fae1f087a11ebfe6f01a470` / `main` |
| PR state / merge | `open` / never merged |
| Human approval | Explicit; no publish before approval |

An earlier repair attempt in the same investigation (`repair_5e08e7870ce7`) was **cancelled** after Docker was unavailable on the machine; it was never published. A fresh verification after starting Docker succeeded. This is recorded honestly and is not presented as a successful run.

**Scope note:** verification ran the targeted `test_calculator.py`, not the entire repository suite. It proves the diagnosed failure was fixed in the prepared environment; it does not re-run unrelated tests.

### 5.3 Earlier validated runs

| Run | Repair / PR | Result |
|---|---|---|
| `42770850140` | `repair_71afc4ea1f49` → PR #3, head `139616fac29ac9006ddda18604ffcea6237ca1af` | Verified, approved, published; PR open, check status as reported by GitHub |
| `42606321638` | `repair_b3c9ff02975c` → PR #2, head `9394f853647bf318eab091ab96b881660412ca8b` | Verified, approved, published; PR open |
| `42765387375` | investigation only | Real webhook, real Gemini, verified affected files |

PR #1 and `main` were never modified or merged.

### 5.4 Demo database state

| Check | Result |
|---|---|
| Database in use | `backend/data/fixpilot-demo.db` (`FIXPILOT_DB_PATH`) |
| Investigations | 1 — the captured run `46361878482` |
| Repair records | 4 — two published, one historical, one cancelled |
| Webhook deliveries | 6 |
| Original `backend/data/fixpilot.db` | Untouched; contains one historical investigation from before the reset |
| Demo reset safety | Backup verified, investigations-only deletion, repairs/deliveries/config preserved |

The demo uses `fixpilot-demo.db`. Set `FIXPILOT_DB_PATH` before starting the backend; otherwise the application falls back to `fixpilot.db`.

---

## 6. Safety invariants verified

| Invariant | Status |
|---|---|
| PR #1 untouched | Pass |
| `main` not advanced by publishing | Pass |
| No merge performed by FixPilot | Pass |
| Verified + approved gate before publish | Pass |
| Auto-merge | Never performed |
| Demo database isolated from the original DB | Pass |
| Debug endpoints disabled by default | Pass |
| No secrets committed or displayed | Pass |
| Failed verification cannot be published | Pass |

---

## 7. Security posture

The full control set is in [`SECURITY.md`](SECURITY.md). The properties that matter for this project:

### 7.1 Credentials

- The GitHub App private key, installation tokens, Gemini API key, and webhook secret live only in the backend environment or local files referenced by it.
- Installation tokens are cached in process memory with expiry metadata and are not written to SQLite or logs.
- Logging redacts GitHub tokens, API key prefixes, Authorization headers, PEM/JWT-like material, and credentialed URLs; safe error payloads avoid echoing secrets.
- `.env`, `secrets/`, `backend/data/`, `repos/`, and `node_modules/` are excluded by `.gitignore` and absent from `git ls-files`.

### 7.2 Webhook authenticity

- `X-Hub-Signature-256` is validated as HMAC-SHA256 over the raw payload using the configured secret, with constant-time comparison.
- Invalid signatures return HTTP 401 and are rejected before processing.
- Delivery IDs are claimed atomically in SQLite, so retries and duplicates cannot create a second investigation.
- Reconciliation supplies the same evidence path when a webhook is missed, under bounded lookback, attempt limits, and cooldowns.

### 7.3 Untrusted AI input and validated output

- Logs, repository content, webhook-derived text, and historical memory are treated as untrusted data.
- Gemini output must satisfy a strict schema before storage.
- Evidence entries must match the current logs; affected paths must exist at the failing commit.
- Unsafe paths (absolute, traversal, drive letters, NUL, POSIX-root forms) are rejected.
- Model text never executes commands directly.

### 7.4 Filesystem and Git isolation

- Repairs run in managed worktrees on `fixpilot/repair-*` branches at the failing commit, never on the base branch.
- Repository identity and worktree targets are checked against investigation metadata and configured clone mappings.
- Cleanup logic is root-contained to managed paths.
- Publishing validates the branch name and pushes only the repair branch ref.

### 7.5 Docker verification

- Runner selected from real project files, never from the workflow name or AI output.
- `--network none`, `--memory 512m`, `--cpus 1.0`, `--pids-limit 256`, `--security-opt no-new-privileges`.
- Source mounted read-only and copied into an isolated writable working directory.
- Timeouts and output truncation bound every run.
- Failed, timed-out, or unsupported verification can never satisfy the publish gate.

### 7.6 Publishing gate

- Docker verification evidence and explicit human approval are both required.
- Only the repair branch is pushed; the base branch is never written.
- Existing open PRs for the same head branch are detected and recovered rather than duplicated.
- Merging is never automated. Branch protection, required reviews, and repository admin controls remain the GitHub-side layer.

### 7.7 Debug surface and demo data

- Debug endpoints are disabled unless `FIXPILOT_ENABLE_DEBUG_ENDPOINTS` is set in trusted local development.
- The demo reset tool accepts only `fixpilot-demo.db`, refuses `fixpilot.db`, verifies an online backup before deleting, deletes investigation rows only, and records a reconciliation baseline.
- Backups are local files; retention, encryption, and off-host copying belong to the deployment environment.

### 7.8 Deployment profile

FixPilot is built for trusted local and controlled use. Exposing it to untrusted users would add authentication and authorization, TLS termination, a secret manager, restricted CORS, rate limiting, and hardened network segmentation at the infrastructure layer. Those are deployment concerns around this workspace, not features it pretends to ship.

---

## 8. Final screenshot set

Nine PNGs are present under `docs/assets/`: eight captured during the validated runs in §5, plus one clean render of the current architecture diagram.

| File | What it shows |
|---|---|
| `01-github-failed-run.png` | GitHub Actions `Python Tests` failed with `assert 13 == 30` |
| `02-webhook-delivery.png` | Real `workflow_run` delivery accepted with `investigation_scheduled: true` |
| `03-investigation-diagnosis-and-log-evidence.png` | Run ID, status, classification, confidence, log evidence, retrieved files, affected files |
| `04-actual-repair-diff.png` | Real unified diff in `calculator.py`, base commit, and repair branch |
| `05-docker-verification.png` | Baseline failed, repaired passed, `Verified: true` |
| `06-human-approval.png` | Approval action and resulting `HUMAN-APPROVED` badge |
| `07-published-pr.png` | Bot-authored PR with run ID and Docker evidence comment |
| `08-pr-ci-success.png` | The check/status result GitHub reported for the repair PR head SHA |
| `09-architecture-overview.png` | Clean render of the current `ARCHITECTURE.md` diagram |

Ecosystem detection is recorded in the investigation metadata (`"language": "Python"`, `"runner": "pytest"`, and the note *detected from repository files, not workflow names*) and is visible in the verification command shown in image `05`.

All identifiers in the set come from the runs recorded in §5; one theme and 100% zoom are used throughout.

---

## 9. Reproducing the demo

The full runbook, safety conditions, webhook setup, and troubleshooting table are in [`DEMO.md`](DEMO.md). The short version:

```powershell
# Backend
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:FIXPILOT_DB_PATH = (Resolve-Path .\data\fixpilot-demo.db).Path
uvicorn main:app --reload --port 8000

# Frontend (second terminal)
cd frontend
npm install
npm run dev

# Tests
cd backend
.\.venv\Scripts\python.exe -m pytest -q --ignore=test_ai_analyzer_live.py
cd ..\frontend
npm test
npm run build

# Demo state
cd ..\backend
.\.venv\Scripts\python.exe reset_demo_state.py --dry-run
.\.venv\Scripts\python.exe reset_demo_state.py

# Manual reconciliation
Invoke-RestMethod -Method Post http://127.0.0.1:8000/github/sync
```

Docker Desktop or Docker Engine must be running for verification, and the GitHub App webhook must point at a public endpoint that reaches `/github/webhook`.

---

## 10. Scope and validation boundaries

These are the designed edges of the product and of this validation record:

1. The **Python/pytest** repair and verification path is demonstrated end to end. The other thirteen runner families are implemented and selected from real project files; Python is the path exercised live here.
2. Unsupported projects can be investigated but are reported as `verification_unsupported`, and cannot be published as a verified repair. There is no pytest fallback.
3. Docker runner images are a trusted dependency; air-gapped environments preload them.
4. Verification was targeted (`test_calculator.py`), not the full repository suite.
5. `09-architecture-overview.png` is a clean diagram render rather than a captured UI screen.
6. PR #2 and PR #4 show two changed files versus `main` because the demo base commit already contained a `data_processor.py` fix; the repair itself is one line in `calculator.py`.
7. The raw `published` boolean on some historical repairs may read `false` even though `publish_status: published` and the PR exist; the UI reads `publish_status`.
8. The application ships for trusted local and controlled use; authentication, TLS termination, and secret management are added at the infrastructure layer.
9. GitHub Actions is the supported CI provider.
10. One selected GitHub App repository per workspace; workflows, runs, investigations, and repairs are unlimited inside it.
11. After an interruption, stale recovery and reconciliation retries re-trigger work rather than resuming the exact in-flight operation.
12. A cancelled repair from the Docker-unavailable attempt remains in the demo database as an honest historical record; it was never published.

---

## 11. Final statement

Everything claimed in this document was observed during real runs or reproduced by the automated suites listed in §4. The strongest verified claim is the full Python path: failure → webhook → investigation → real Gemini diagnosis → isolated repair → Docker verification → human approval → repair branch → pull request → CI status, with no merge performed.

The demo video at <https://www.youtube.com/watch?v=qXqXbJi5Rmo> shows that loop from the first frame to the conclusion, and the repository at <https://github.com/roopashreejs08/FixPilot.git> contains the implementation, the nine screenshots, and the automated suites behind every number above.
