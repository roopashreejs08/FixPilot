# FixPilot — Final Validation & Demo Capture Guide

**Date:** 2026-11-30
**Scope:** Implemented product areas — GitHub App ingestion, persistence, Gemini investigation, dashboard, generic CI/CD support, reconciliation/recovery, repair, Docker verification, human approval, and publishing.
**Demo target:** `roopashreejs08/fixpilot-test-repo`
**Implementation verdict:** **Complete and working**, with the explicit limitations in §11.
**Submission verdict:** **Not yet submittable** — see §9. One blocker remains: the demo video has not been recorded and linked. The public repository is live at `https://github.com/roopashreejs08/FixPilot.git` on `main` (latest commit `8f968fd`).

This document replaces the earlier step-by-step validation report. It is the **final evaluation record plus the capture guide** for recording the demo video and screenshots.

---

## 1. Final evaluation summary

| Dimension | Verdict | Basis |
|---|---|---|
| Feature completeness | **Pass** | All implemented areas exercised; see §3 |
| Automated verification | **Pass** | 290 backend tests, 16 frontend tests, production build; see §4 |
| Real webhook-triggered investigation | **Pass** | Run `46361878482`, `source=webhook`, real Gemini; see §5.1 |
| Repair → verify → approve → publish | **Pass** | Run `46361878482` → PR #4; see §5.2 |
| Safety model | **Pass** | Human approval gate, no auto-merge, branch-only push; see §6 |
| Documentation | **Pass** | Six Markdown documents aligned with the implementation |
| Demo video | **Missing** | `docs/assets/demo/` is empty; no `.mp4`/`.webm` anywhere in the repo |
| Screenshot evidence | **Complete** | Nine fresh files in `docs/assets/` — eight from the final run plus a clean architecture render; see §7 |
| Public repository | **Published** | `https://github.com/roopashreejs08/FixPilot.git`, branch `main`, commits `626a2af` → `8f968fd`; clean clone and secret scan verified |

---

## 2. What FixPilot does

FixPilot watches GitHub Actions. When a workflow fails, it opens a real investigation: it pulls the run logs and the relevant source files at the failing commit, detects the project ecosystem from repository files, and sends the evidence to Gemini for a structured root-cause diagnosis. If the user requests one, it proposes a minimal patch in an isolated worktree, runs the project's own tests before and after the patch inside a restricted Docker container, and only then — after explicit human approval — pushes a repair branch and opens a pull request. It never merges.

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
    I -- No --> J[Blocked / unsupported]
    I -- Yes --> K[Repair branch + PR]
    K --> L[PR/CI status refresh]
    L --> M[Human merge only]
```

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
- Stale `processing` deliveries are recovered instead of staying stuck forever.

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

### Real webhook-triggered investigation — **Complete**

- A genuine failing run on `main` produced a real webhook delivery.
- FixPilot created the investigation automatically with `source=webhook`.
- Diagnosis came from real Gemini and was persisted with validated affected files.
- See the verified field values in §5.1.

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

The suite contains no known failing tests. Mocked unit tests are not presented anywhere as live GitHub/Gemini/Docker evidence.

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
| `42770850140` | `repair_71afc4ea1f49` → PR #3, head `139616fac29ac9006ddda18604ffcea6237ca1af` | Verified, approved, published; PR open, checks green |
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

The original database must not be used for the demo. Set `FIXPILOT_DB_PATH` before starting the backend; otherwise the application falls back to `fixpilot.db`.

---

## 6. Safety invariants verified

| Invariant | Status |
|---|---|
| PR #1 untouched | Pass |
| `main` not advanced by publishing | Pass |
| No merge performed by FixPilot | Pass |
| Verified + approved gate before publish | Pass |
| Auto-merge | Not implemented |
| Demo database isolated from the original DB | Pass |
| Debug endpoints disabled by default | Pass |
| No secrets committed or displayed | Pass |
| Failed verification cannot be published | Pass |

---

## 7. Final screenshot set

Nine PNGs are present under `docs/assets/`: eight captured from the final live run (`46361878482`) and one clean render of the current architecture diagram. The table below defines what each file shows.

| File | What it proves |
|---|---|
| `01-github-failed-run.png` | GitHub Actions `Python Tests` failed with `assert 13 == 30` |
| `02-webhook-delivery.png` | Real `workflow_run` delivery accepted with `investigation_scheduled: true` |
| `03-investigation-diagnosis-and-log-evidence.png` | Run ID, status, classification, confidence, log evidence, retrieved files, affected files |
| `04-actual-repair-diff.png` | Real unified diff in `calculator.py`, base commit and repair branch |
| `05-docker-verification.png` | Baseline failed, repaired passed, `Verified: true` |
| `06-human-approval.png` | Approval action and resulting `HUMAN-APPROVED` badge |
| `07-published-pr.png` | Bot-authored PR with run ID and Docker evidence comment |
| `08-pr-ci-success.png` | GitHub check success on the PR head SHA |
| `09-architecture-overview.png` | Clean render of the current `ARCHITECTURE.md` diagram |

**Deliberate omission:** there is no separate ecosystem-detection screenshot. Ecosystem detection is recorded in the investigation metadata (`"language": "Python"`, `"runner": "pytest"`, and the note *detected from repository files, not workflow names*) and is already visible in the verification command shown in image `05`. No claim is made that a separate image exists.

**Also note:** keep one theme and 100% zoom across captures; all identifiers must come from the same recorded run.

---

## 8. Demo capture guide

Follow this section while recording. The rule is simple: **every identifier on screen must come from the run you just performed.** Do not reuse old IDs, and do not pre-fill expected values.

### 8.1 Pre-flight (before pressing record)

1. Docker Desktop running: `docker info` must print a full **Server:** section.
2. Backend running with the demo database selected:
   ```powershell
   cd C:\FixPilot\backend
   $env:FIXPILOT_DB_PATH = "C:\FixPilot\backend\data\fixpilot-demo.db"
   .\.venv\Scripts\python.exe -m uvicorn main:app --reload --port 8000
   ```
   In **CMD**, use `set FIXPILOT_DB_PATH=C:\FixPilot\backend\data\fixpilot-demo.db` instead of `$env:...`.
3. Open `http://127.0.0.1:8000/health` once; expect `{"status":"ok"}`.
4. Frontend running at `http://localhost:5173`.
5. Gemini key present in `backend/.env`.
6. Tunnel active and the GitHub App webhook URL points at `https://<endpoint>/github/webhook` with the matching secret. A new quick tunnel requires updating the webhook URL.
7. Reset to a clean state, then confirm it:
   ```powershell
   .\.venv\Scripts\python.exe reset_demo_state.py --dry-run
   .\.venv\Scripts\python.exe reset_demo_state.py
   ```
8. Confirm the dashboard shows the empty state.
9. Close unrelated tabs, notifications, terminals with secrets, and any `.env` on screen.
10. Use 1920×1080 or larger and one consistent theme.

### 8.2 Video storyboard (target 7 minutes)

| Time | Scene | What to do | Must be visible |
|---|---|---|---|
| 0:00–0:25 | Hook | State the problem: CI fails, logs are painful, fixes are risky | Title + one-line pitch |
| 0:25–0:55 | Architecture | Show the current diagram from `ARCHITECTURE.md` | Frontend, backend, SQLite, Gemini, Docker, GitHub |
| 0:55–1:25 | Clean state | Show empty dashboard and running services | 0 investigations, `/health` OK |
| 1:25–2:20 | Trigger failure | Run `Python Tests` via `workflow_dispatch` and open Actions | Workflow run, failed job, assertion in log |
| 2:20–3:00 | Ingestion | Show the webhook delivery | Accepted response, delivery ID |
| 3:00–4:00 | Investigation | Open the new investigation | Run ID, workflow metadata, classification, confidence, evidence, affected files |
| 4:00–5:00 | Repair | Propose repair, open the diff | Isolated worktree, real diff, base branch untouched |
| 5:00–6:05 | Verification | Run verification | Baseline fails, repaired passes, `Verified true` |
| 6:05–6:45 | Approval | Approve explicitly | Approval action, then approved state |
| 6:45–7:40 | Publish | Publish, open the PR | Repair branch, PR created, bot comment with run ID |
| 7:40–8:20 | CI | Refresh PR/CI, show checks on the PR commit | Check status from GitHub, PR still open |
| 8:20–9:00 | Close | State what is verified and what is not | Human merge only; Python-only live verification |

**Narration rule:** say *"Python is demonstrated end to end; the other 13 ecosystems are implemented and selected from project files but not individually live-validated."* Do not imply broader coverage.

AI voice-over, AI background music, and Canva intro/outro cards are fine. Do not use AI to generate screenshots, UI, PR pages, or fake log output.

### 8.3 Screenshot checklist

Capture these while the recording session is live. All nine target files exist with the exact names below; re-capture only if you re-record the demo.

| Target file | Capture | Must show | Reject if |
|---|---|---|---|
| `01-github-failed-run.png` | Actions run page, log expanded | Repo, workflow name, run number, failed job, failing assertion | Log collapsed, no assertion, wrong repo |
| `02-webhook-delivery.png` | GitHub App → Recent Deliveries → Response | Delivery ID, 2xx response, `accepted: true`, `investigation_scheduled: true` | Error response, no delivery body, tunnel URL visible |
| `03-investigation-diagnosis-and-log-evidence.png` | Dashboard investigation report | Run ID, status, classification, confidence, evidence, affected files, workflow metadata | Only half the report, no run ID |
| `04-actual-repair-diff.png` | Repair card scrolled to diff | Real unified diff, files changed, base commit, branch | Empty diff, unrelated files, base branch modified |
| `05-docker-verification.png` | Verification panel | Baseline failed, repaired passed, `Verified true`, image ID | Single status only, no comparison |
| `06-human-approval.png` | Approval control **and** result | The approve action plus the resulting approved badge | Badge only, no action |
| `07-published-pr.png` | PR page | Bot author, branch → base, files changed, Docker verification comment | PR closed/merged |
| `08-pr-ci-success.png` | PR Checks tab | Check run on the PR head SHA, success | Check from another commit |
| `09-architecture-overview.png` | Clean render of the current `ARCHITECTURE.md` diagram | Full current diagram, legible at 1600 px+ | Screenshot of document headings or old "allowlist" wording |

### 8.4 Evidence validity rules

1. One run, one story: the run ID in Actions, the investigation, and the PR body must match.
2. Never fabricate or retype a run ID, PR number, SHA, or test result.
3. If the webhook is missed, show reconciliation and say "discovered by reconciliation" — that is a feature, not a failure.
4. If verification is unsupported, show it; do not edit the result.
5. No `.env`, tokens, App private keys, webhook secrets, or tunnel hostnames on screen.
6. Do not show another repository's data.
7. Keep the database on `fixpilot-demo.db`; the original `fixpilot.db` must not appear in the demo.

### 8.5 Post-capture verification

1. Cross-check the run ID across all shots:
   ```powershell
   Invoke-RestMethod http://127.0.0.1:8000/github/investigations
   ```
2. Confirm the investigation's `run_id`, `source`, and affected files match the video.
3. Confirm the PR number and head SHA on the PR page match the repair record.
4. Re-read every image for secrets and personal data.
5. Confirm text is legible at 100% zoom in the Markdown preview.

### 8.6 Files and naming

- Screenshots: `docs/assets/`, `NN-kebab-name.png` convention.
- Video: `docs/assets/demo/fixpilot-demo-<YYYY-MM-DD>.mp4`.
- After upload, add the link to `README.md` and §9 of this document.
- If you replace an image, keep the filename stable so existing links continue to work.

---

## 9. What is left before submission

### P0 — blocking

- [x] **Publish the repository.** Done: `https://github.com/roopashreejs08/FixPilot.git`, branch `main`. Initial commit `626a2af`, latest commit `8f968fd` (`updated readme`). `.env`, `secrets/`, `backend/data/`, `repos/`, and `node_modules/` are excluded by `.gitignore` and absent from `git ls-files`.
- [x] **Verify a clean clone works.** Done: a fresh clone into a temporary folder contained only `.gitignore`, `README.md`, `backend/`, `docs/`, and `frontend/` — no secrets, data, venv, or dependencies. The main working tree passed 290 backend tests, 16 frontend tests, and the production build.
- [ ] **Record and upload the demo video** following §8. No video file currently exists.
- [ ] **Add the video link** to `README.md` and to this section.

### P1 — quality

- [ ] Confirm no internal notes or scratch files remain in the public repo.
- [ ] Confirm all nine images in `docs/assets/` render legibly in the Markdown preview.

### P2 — polish

- [ ] Add a `LICENSE` file if the hackathon requires one.
- [ ] Prepare the submission-form text: problem, solution, stack, demo link, repo link, screenshots.
- [ ] Optional: validate JavaScript/TypeScript, Go, and Java with the same loop, then update the support tables with real results. Do not claim these until actually run.

---

## 10. Reproduction commands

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

---

## 11. Honest limitations

1. Only **Python** repair and verification are demonstrated end to end. The other 13 runner families are implemented and selected from real project files but were not individually live-validated.
2. Unsupported projects can be investigated but cannot be marked verified or published as a verified repair. There is no pytest fallback.
3. Docker runner images are a trusted dependency; air-gapped environments must preload them.
4. Verification was targeted (`test_calculator.py`), not the full repository suite.
5. Eight screenshots are captured from the final run; `09-architecture-overview.png` is a clean diagram render, not a captured UI screen.
6. PR #2 and PR #4 show two changed files versus `main` because the demo base commit already contained a `data_processor.py` fix; the repair itself is one line in `calculator.py`.
7. The raw `published` boolean on some historical repairs may remain `false` even though `publish_status: published` and the PR exists; the UI reads `publish_status`.
8. No production authentication/authorization or deployment hardening is implemented.
9. GitHub integration is Actions-specific; other CI providers are not supported.
10. Multi-repository onboarding is not implemented.
11. In-flight work is not automatically resumed after interruption, though stale recovery and reconciliation retries reduce stuck states.
12. A cancelled repair remains in the demo database from an attempt made while Docker was unavailable; it was never published.

---

## 12. Final statement

Everything claimed in this document was observed during real runs or reproduced by the automated suites listed in §4. The system's strongest verified claim is the full Python path: failure → webhook → investigation → real Gemini diagnosis → isolated repair → Docker verification → human approval → repair branch → pull request → CI status, with no merge performed.

The parts that are implemented but not individually live-validated are labeled as such, and the demo must say the same. The public repository is live; the only remaining blocker is factual, not technical: the demo video has not yet been recorded and linked.
