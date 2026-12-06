# FixPilot

**FixPilot is an AI-powered CI/CD failure investigation and recovery workspace.** It takes a failed GitHub Actions run, collects the real logs and source files at the failing commit, and uses the **Google Gemini API** to produce an evidence-backed root-cause report. It then proposes a minimal repair in an isolated Git worktree, proves it in Docker against the original failure, and — only after explicit human approval — pushes the repair branch and opens a pull request. FixPilot never merges; merging stays a human decision.

Live AI analysis requires a `GEMINI_API_KEY` in `backend/.env`; the backend starts without it, and diagnosis/repair are the only features that need it. Setup also requires a GitHub App installed on the target repository with `workflow_run` webhook access.

---

## Why FixPilot?

A failed CI run usually means reading a long log, finding the real cause, writing a fix, and proving the fix works. FixPilot reduces that manual loop:

- Preserves the real workflow, run, branch, and commit metadata.
- Detects the project language from real files — not from the workflow name.
- Gathers logs and source evidence from the failing commit.
- Uses the **real Google Gemini API** for a structured diagnosis.
- Creates a repair in an isolated Git worktree and shows the actual diff.
- Verifies baseline vs. repaired behaviour in restricted Docker containers.
- Requires human approval before publishing a PR.

---

## How FixPilot works

```mermaid
flowchart LR
    A[CI run fails] --> B[Webhook or reconciliation]
    B --> C[Logs + workflow metadata + source evidence]
    C --> D[Gemini diagnosis + validation]
    D --> E[Dashboard investigation]
    E --> F[Isolated repair + real diff]
    F --> G[Docker verification]
    G --> H[Human approval]
    H --> I[Repair branch + PR, no auto-merge]
```

1. **Detect** — GitHub sends a `workflow_run` webhook. If a webhook is missed, periodic reconciliation finds the failed run through the GitHub API.
2. **Investigate** — FixPilot retrieves logs, workflow metadata, the project ecosystem, and bounded source context.
3. **Diagnose** — Gemini returns a structured diagnosis. Evidence must match the current logs, and affected files must exist in the repository.
4. **Repair** — A minimal patch is applied in an isolated worktree at the failing commit. The real diff is shown for review.
5. **Verify** — Docker runs the baseline and repaired checks with a runner selected from the project files. Unknown projects are reported as `verification_unsupported` instead of guessing.
6. **Publish** — After explicit approval, FixPilot pushes only the repair branch and creates or recovers a PR. CI status can be refreshed. No merge is performed.

---

## What is supported

| Area | Status |
|---|---|
| GitHub Actions webhook ingestion | Implemented and live-tested |
| Reconciliation for missed webhooks | Implemented and tested |
| Workflow/run metadata preservation | Implemented and live-tested |
| Ecosystem detection (14 ecosystems) | Implemented and tested |
| Gemini investigation with evidence validation | Implemented and live-tested |
| Affected-file validation | Implemented and tested |
| Isolated repair worktrees and real diffs | Implemented and live-tested |
| Language-aware Docker verification | Implemented; **Python path demonstrated end to end** |
| Other language runners | Implemented and selected from real project files; Python is the end-to-end validated path |
| Human approval and controlled publishing | Implemented and live-tested |
| Automatic merge | **Never performed — merging is a human decision** |

Supported verification families: Python (pytest), Node, Maven, Gradle, Go, Cargo, CMake/Make, .NET, Ruby, PHP, Dart/Flutter, Swift, SBT, and Mix. If no supported ecosystem is detected, verification is explicitly marked unsupported.

> **Scope:** The current product is configured for one selected GitHub App repository. It supports multiple workflows, runs, investigations, and repairs inside that repository. Onboarding several repositories at once sits outside this workspace by design.

---

## Folder structure

```text
FixPilot/
├── README.md
├── docs/
│   ├── ARCHITECTURE.md            # Components, data flow, APIs, trust boundaries
│   ├── SECURITY.md                # Security controls and trust boundaries
│   ├── DEMO.md                    # Demo runbook and reset procedure
│   └── FINAL_VALIDATION.md        # Final validation and demo walkthrough
├── backend/
│   ├── main.py                    # FastAPI routes and investigation orchestration
│   ├── ai_analyzer.py             # Real Gemini diagnosis and validation
│   ├── github_auth.py             # GitHub App auth and REST helpers
│   ├── github_discovery.py        # Repository discovery
│   ├── webhook_handler.py         # Webhook signature and workflow_run parsing
│   ├── failure_policy.py          # Shared conclusion/failure classification
│   ├── ecosystem.py               # Language/ecosystem detection
│   ├── reconciliation.py          # Missed-webhook discovery, retries, recovery
│   ├── reset_demo_state.py        # Guarded demo backup/reset
│   ├── investigation_store.py     # SQLite persistence and dedupe
│   ├── failure_memory.py          # Similar-failure retrieval
│   ├── repair_manager.py          # Repair plans, worktrees, diffs
│   ├── verification_manager.py    # Language-aware Docker verification
│   ├── publish_manager.py         # Approval-gated PR publishing
│   ├── logging_utils.py           # Structured logging and secret redaction
│   ├── connection_store.py        # Safe connection metadata
│   ├── requirements.txt
│   ├── .env.example
│   ├── data/
│   │   ├── fixpilot.db            # Original local DB — do not reset/delete
│   │   ├── fixpilot-demo.db       # Demo DB used by the demo guide
│   │   └── backups/               # Verified backups from the reset tool
│   └── test_*.py
└── frontend/
    ├── package.json
    ├── .env.example
    ├── vite.config.js
    └── src/
        ├── main.jsx
        ├── App.jsx
        ├── investigationMapping.js
        ├── investigationMapping.test.js
        ├── App.css
        └── index.css
```

---

## Prerequisites

- **Python 3.11+**
- **Node.js 18+** and npm
- **Git**
- **Docker Desktop** or Docker Engine
- A **GitHub account** with a GitHub App installed on the target repository
- A **Google Gemini API key**

---

## Installation

### 1. Clone the project

```bash
git clone <your-repository-url>
cd FixPilot
```

### 2. Backend setup

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

macOS/Linux:

```bash
cd backend
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 3. Frontend setup

```powershell
cd frontend
npm install
```

### 4. Configure environment variables

Run these two commands from the **repository root**:

```powershell
Copy-Item backend\.env.example backend\.env
Copy-Item frontend\.env.example frontend\.env
```

Then edit `backend/.env` with your local values.

Minimum backend configuration:

```dotenv
GITHUB_APP_ID=
GITHUB_PRIVATE_KEY_PATH=
GITHUB_WEBHOOK_SECRET=
GEMINI_API_KEY=
GEMINI_MODEL=
```

Useful optional settings:

| Variable | Default | Purpose |
|---|---:|---|
| `FIXPILOT_DB_PATH` | `backend/data/fixpilot.db` | SQLite database path; set it to `backend/data/fixpilot-demo.db` for the demo |
| `FIXPILOT_REPAIR_REPO_PATH` | local clone | Repository clone used for repairs |
| `FIXPILOT_REPAIR_WORKTREE_ROOT` | managed folder | Root for baseline/repair worktrees |
| `FIXPILOT_SYNC_INTERVAL_SECONDS` | `60` | Reconciliation interval |
| `FIXPILOT_INVESTIGATION_TIMEOUT_SECONDS` | `300` | Per-investigation timeout |
| `FIXPILOT_INVESTIGATION_STALE_SECONDS` | `900` | Stale-investigation recovery threshold |
| `FIXPILOT_SYNC_MAX_ATTEMPTS` | `3` | Retry limit |
| `FIXPILOT_VERIFY_TIMEOUT_SECONDS` | `180` | Docker verification timeout |
| `FIXPILOT_ENABLE_DEBUG_ENDPOINTS` | `false` | Local debug endpoints only |

Frontend:

```dotenv
VITE_API_BASE_URL=http://127.0.0.1:8000
```

**Never commit real secrets.** Keep `.env`, private keys, tokens, and webhook secrets out of Git, screenshots, and logs.

---

## Connect a GitHub repository

1. **Create a GitHub App** in your account or organization settings.
2. **Generate a private key** and point `GITHUB_PRIVATE_KEY_PATH` to it.
3. Set the App ID in `GITHUB_APP_ID`.
4. **Install the App** on the target repository.
5. Set the **webhook URL** to `https://<your-public-endpoint>/github/webhook`.
6. Set the **webhook secret** to the same value as `GITHUB_WEBHOOK_SECRET`.
7. Subscribe to **`workflow_run`** events.
8. Grant these repository permissions:
   - **Actions:** read workflow runs and logs
   - **Contents:** read source files; write repair branches
   - **Metadata:** read
   - **Pull requests:** read/write
   - **Checks / commit statuses:** read

GitHub cannot reach `localhost`. For local development, expose the backend with a secure tunnel you control. Do not commit or share the tunnel URL.

---

## Run FixPilot

### Start the backend

```powershell
cd backend
.\.venv\Scripts\Activate.ps1

# For the demo, select the demo database explicitly:
$env:FIXPILOT_DB_PATH = (Resolve-Path .\data\fixpilot-demo.db).Path

uvicorn main:app --reload --port 8000
```

In **CMD**, use `set FIXPILOT_DB_PATH=C:\FixPilot\backend\data\fixpilot-demo.db` instead of `$env:...`. Without this setting the backend falls back to `fixpilot.db`.

- API: `http://127.0.0.1:8000`
- Swagger UI: `http://127.0.0.1:8000/docs`
- Health: `http://127.0.0.1:8000/health`

### Start the frontend

```powershell
cd frontend
npm run dev
```

Open the URL printed by Vite (normally `http://localhost:5173`).

### Check the setup

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
docker info
```

---

## Use FixPilot

1. Open the dashboard.
2. Let a GitHub Actions workflow fail, or use an existing failed run discovered by reconciliation.
3. Open the new investigation and review the diagnosis, evidence, affected files, and workflow metadata.
4. Select **Propose repair** and inspect the actual diff.
5. Run verification and confirm the baseline/repaired results.
6. Approve the repair only if the diff and evidence are correct.
7. Publish, then review the created PR and CI status in GitHub.
8. Merge manually in GitHub if appropriate — FixPilot will not merge it.

---

## Testing

Run backend tests from `backend/`:

```powershell
.\.venv\Scripts\python.exe -m pytest -q --ignore=test_ai_analyzer_live.py
```

Run frontend checks from `frontend/`:

```powershell
npm test
npm run build
```

### Verified results

| Check | Result |
|---|---|
| Backend regression (live Gemini test excluded) | **290 passed, 0 failed** |
| Analyzer-focused suite | **28 passed** |
| Ecosystem regression suite | **27 tests** |
| Frontend tests | **16 passed** |
| Production build | **Successful** |
| Real webhook investigation | **Verified** |
| Fresh demo state | Verified backup and SQLite integrity `ok`; reset clears investigations only |

The optional live Gemini test is excluded from the default run:

```powershell
$env:GEMINI_INTEGRATION_TEST='1'
$env:GEMINI_API_KEY='<your-key-locally-only>'
.\.venv\Scripts\python.exe -m pytest test_ai_analyzer_live.py -v -m integration
```

Latest evidence: failing workflow run `46361878482` (`Python Tests`, `workflow_dispatch`, `main`) produced a real webhook delivery, an investigation with `source=webhook`, a real Gemini diagnosis with verified affected files, a Docker-verified repair, and PR #4. See [final validation](docs/FINAL_VALIDATION.md).

---

## Demo reset

The demo database can be reset without touching the original database:

```powershell
cd backend

# Preview first
.\.venv\Scripts\python.exe reset_demo_state.py --dry-run

# Perform the guarded reset
.\.venv\Scripts\python.exe reset_demo_state.py
```

The tool only accepts `fixpilot-demo.db`, explicitly refuses `fixpilot.db`, creates and verifies a backup first, deletes investigation rows only, preserves repairs/webhook deliveries/GitHub configuration, and records a reconciliation baseline so cleared runs are not immediately re-imported.

---

## Safety

- Webhooks are verified with HMAC-SHA256 and deduplicated durably in SQLite.
- Logs, repository content, and historical memory are treated as untrusted AI input.
- Gemini output is schema- and evidence-validated.
- Affected and repair paths are validated; invented files are rejected.
- Repairs run in isolated worktrees at the failing commit, never on the base branch.
- Verification uses `--network none`, resource limits, `no-new-privileges`, and bounded output.
- Unsupported verification is reported honestly.
- Publishing requires verified evidence **and** explicit human approval.
- FixPilot never pushes to the base branch and never auto-merges.
- Debug endpoints are disabled by default.

See [`docs/SECURITY.md`](docs/SECURITY.md) for the full controls and trust boundaries.

---

## Scope and design boundaries

FixPilot runs against one connected GitHub App repository, in a trusted local environment. Those boundaries are deliberate:

- **Language coverage.** The Python/pytest repair and verification path is demonstrated end to end. The other thirteen runner families are implemented and selected from real project files.
- **Repository scope.** One selected GitHub App repository per workspace, with any number of workflows, runs, investigations, and repair attempts inside it.
- **Verification target.** Verification runs the test scope selected from the project files, which is narrower than a full repository suite.
- **Execution dependency.** Docker is required for verification, and runner images must be pullable or preloaded.
- **CI integration.** GitHub Actions is the supported provider.
- **Merge policy.** Merging is never automated.
- **Deployment profile.** Built for trusted local and controlled use. Multi-tenant exposure would add authentication, TLS termination, and secret management at the infrastructure layer.

---

## Documentation

- **Demo video:** <https://www.youtube.com/watch?v=qXqXbJi5Rmo>
- **Repository:** <https://github.com/roopashreejs08/FixPilot.git>

- [Architecture](docs/ARCHITECTURE.md) — components, data flow, APIs, trust boundaries, and the demo loop
- [Security](docs/SECURITY.md) — credentials, trust boundaries, execution isolation, publishing gates
- [Demo guide](docs/DEMO.md) — reproducible runbook, reset procedure, verified evidence
- [Final validation](docs/FINAL_VALIDATION.md) — test results, real-run record, screenshots, video

FixPilot is a working engineering project built for trusted local and controlled use. Every claim above is tied to a real run or to the automated suites in this document.
