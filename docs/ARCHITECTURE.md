# FixPilot Architecture

This document describes the **implemented** architecture of FixPilot as a local/development-oriented AI-assisted CI failure investigation and repair workspace. It is based on the current backend/frontend source code and project configuration.

> **Scope:** One selected GitHub App repository (`roopashreejs08/fixpilot-test-repo` in the documented demo setup) supporting **multiple independent workflows, workflow runs, investigations, and repair attempts** within that repository. **One repository does not mean one workflow, one run, or one repair.**

## A. Architecture introduction

FixPilot combines a React dashboard, a FastAPI backend, GitHub App/webhook integration, GitHub-backed reconciliation, real Gemini-based analysis, SQLite persistence, ecosystem detection, deterministic historical similarity lookup, Git worktree–based repair isolation, language-aware Docker verification, and approval-gated GitHub publishing.

The system is designed so that:
- **Evidence drives decisions:** workflow logs, run metadata, and commit-pinned repository files are primary inputs.
- **AI is validated, not blindly trusted:** Gemini output must satisfy schema, evidence, and affected-file checks.
- **Detection is generic:** workflow/run metadata and the project ecosystem come from GitHub and real repository files, not from hardcoded names or workflow titles.
- **Repairs are isolated:** changes happen in managed worktrees/branches at the failing commit.
- **Verification is evidence-based and language-aware:** baseline and repaired tests run in restricted Docker containers using a runner selected from the real project layout; unsupported projects are reported honestly.
- **Publishing is human-controlled:** verified repairs require explicit approval and are pushed only as repair branches; PRs are never auto-merged.

## A.1 The demo loop, end to end

The demo follows one real failing run (`46361878482`) through every stage of the system. Each row is both a screen in the video and a component in this document.

| # | Stage | What happens | Component |
|---|---|---|---|
| 1 | Failure | `Python Tests` fails on `main`; two assertions fail (`assert 13 == 30`, and an empty-string vs `None` mismatch) | GitHub Actions |
| 2 | Delivery | GitHub sends a signed `workflow_run` webhook; FixPilot returns `200` with an accepted body for the delivery ID | `webhook_handler.py` |
| 3 | Workspace | Backend reports online, the repository is connected, and the approval-first rule is shown on the page | `main.py`, `App.jsx` |
| 4 | Evidence | Logs, workflow metadata, and commit-pinned source files are fetched for the failing commit | `github_auth.py`, `main.py` |
| 5 | Diagnosis | Gemini is called with project context and returns a structured diagnosis that must pass schema and evidence checks | `ai_analyzer.py` |
| 6 | Validation | Evidence must match the current logs; affected paths are checked against the real repository inventory | `ai_analyzer.py` |
| 7 | Persistence | The investigation, workflow metadata, and delivery record are stored and deduplicated | `investigation_store.py` |
| 8 | Repair | A minimal patch is planned and applied inside an isolated worktree on a repair branch at the failing commit | `repair_manager.py` |
| 9 | Diff | The real unified diff is generated and shown for review; the base branch is untouched | `repair_manager.py`, `App.jsx` |
| 10 | Verification | Baseline and repaired commands run in restricted Docker containers; unsupported projects return `unsupported` | `verification_manager.py` |
| 11 | Approval | Publishing is held until a human explicitly approves the verified repair | `publish_manager.py` |
| 12 | Publish | Only the repair branch is pushed, and a pull request is created or recovered | `publish_manager.py` |
| 13 | Review | The PR stays open against `main`; CI/check status is refreshed; merge remains a human action | GitHub, `publish_manager.py` |

## B. Component responsibilities

| Component | Main files | Responsibilities | Boundaries / notes |
|---|---|---|---|
| React frontend | `frontend/src/App.jsx`, `main.jsx`, `investigationMapping.js`, `App.css` | Renders investigations, workflow metadata, diagnosis/evidence, similar failures, repair diffs, verification output, approval/cancel/publish controls, PR/CI status, status filters/search, recovery banners, and verification-unsupported states. Calls backend REST APIs. | No GitHub credentials, no Gemini key, no direct privileged GitHub/Git/Docker operations. |
| FastAPI application | `backend/main.py` | HTTP API, request/response handling, CORS (localhost dev origins), webhook endpoint, startup recovery, reconciliation thread, investigation orchestration, repair/verify/publish endpoints, debug endpoint gating. | Owns privileged orchestration; debug endpoints are opt-in (`FIXPILOT_ENABLE_DEBUG_ENDPOINTS`). |
| GitHub App authentication & API | `backend/github_auth.py` | App JWT creation, installation resolution, installation token retrieval (in-memory cache), GitHub REST calls (repos, workflows/runs/logs metadata, PRs, checks/status), bounded retries, sanitized errors, safe diagnostics. | Tokens/JWT/private keys must never be logged or returned. |
| Repository discovery | `backend/github_discovery.py` | Lists accessible repositories for the installed GitHub App context. | Read-oriented discovery; actual operations validate repository identity. |
| Webhook handler | `backend/webhook_handler.py` | Verifies `X-Hub-Signature-256` (HMAC-SHA256), parses `workflow_run` events, preserves workflow/run metadata (workflow name/ID/path, event, run attempt, branch, commit SHA, repository), normalizes failed-run payloads, delegates durable delivery claim/complete/fail. | Treats webhook payloads as untrusted until signature verified and parsed. |
| Failure policy | `backend/failure_policy.py` | Single source of truth for conclusions: investigates `failure`, `timed_out`, `startup_failure`; classifies `success`, `cancelled`/`canceled`, `skipped`, `neutral`, `stale`, and `action_required` as non-investigated with stable reason codes. Defines retryable and terminal investigation statuses. | Used consistently by webhook, reconciliation, storage, and dashboard logic. |
| Ecosystem detection | `backend/ecosystem.py` | Detects 14 ecosystems from real repository paths/manifests/lockfiles; selects bounded manifest contents; builds compact project context for Gemini; records detection evidence. | Never infers language from the workflow name. Detection is not proof that repair/verification is implemented for that ecosystem. |
| Workflow/log retrieval & investigation flow | `backend/main.py`, `backend/github_auth.py` | Fetches workflow metadata/log context for failed runs and assembles investigation inputs. | Network and log-fetch paths use sanitized errors and bounded retries. |
| Gemini AI analyzer | `backend/ai_analyzer.py` | Lazy Gemini client init (`google-genai`), prompt construction with project context, bounded attempts/retries, JSON extraction, schema validation, exact-log evidence validation, safe affected-path validation, repository-inventory verification, advisory untrusted historical context handling. | Uses **real Gemini API** for product behavior. No hardcoded/rule-based substitute. |
| SQLite persistence | `backend/investigation_store.py` | Stores `investigations`, `repairs`, `webhook_deliveries`, and `app_meta`; durable dedupe claims; restart-safe status transitions; stale-investigation recovery support; targeted SQLite busy retries; JSON record storage. | Default DB path: `backend/data/fixpilot.db` (overridable via `FIXPILOT_DB_PATH`). WAL mode enabled. |
| Reconciliation | `backend/reconciliation.py` | Lists recent workflow runs for connected repositories with pagination, applies the shared failure policy, skips runs already completed or in progress, retries failed/recovery-required investigations within limits/cooldowns, recovers stale investigations, and honours the persisted reconciliation baseline. | Periodic background sync and manual `POST /github/sync`; bounded by lookback, per-pass investigation limit, attempts, and timeouts. |
| Demo reset tool | `backend/reset_demo_state.py` | Filename-guarded backup/reset for `fixpilot-demo.db`: online SQLite backup, integrity/row-count verification, investigation deletion only, preserved repairs/deliveries/config, reconciliation baseline write. | Refuses `fixpilot.db` and any filename other than `fixpilot-demo.db`; supports `--dry-run`. |
| Historical failure memory | `backend/failure_memory.py` | Deterministic similarity retrieval over persisted investigations; bounded ranking/signals (category/error/signature/text/file overlap with guards); formats advisory context for UI/Gemini. | Advisory only. Not model training/fine-tuning. Uses actual stored records only. |
| Repair manager | `backend/repair_manager.py` | Validates repair targets, resolves local repo/worktree roots, generates/applies minimal repairs, creates isolated worktrees/branches at failing commit, captures diffs, validates patch paths against the failing commit, manages repair lifecycle (proposed/approved/rejected/cancelled/published states), cleanup guards. | Never pushes in repair manager; never edits base branch directly. Paths and targets validated. |
| Verification manager | `backend/verification_manager.py` | Detects a verification plan from real project files, selects a language-aware runner and pinned image, prepares dependencies, runs baseline and repaired tests in restricted Docker containers, captures bounded output, compares evidence, and returns explicit `unsupported` when no supported ecosystem exists. | Docker required. Network disabled; resource limits; read-only source mount + isolated writable copy; runners/commands restricted to implemented selections. |
| Publishing manager | `backend/publish_manager.py` | Enforces publish gates (verified + explicit human approval + valid state/branch/worktree), commits local repair work if needed, pushes **repair branch only**, creates/recover PRs, prevents duplicates, refreshes PR/CI status while preserving prior valid status on refresh failure. | No base-branch push (application-level checks), no auto-merge. Uses GitHub App installation-token Git HTTP auth for the local push operation; avoid treating this as GitHub-side branch protection. |
| Structured logging/redaction | `backend/logging_utils.py` | JSON logging, event helpers, redaction of tokens/JWTs/keys/headers/credentialed URLs, safe error payloads. | Best-effort redaction; code should still avoid logging secrets intentionally. |
| Connection store | `backend/connection_store.py` | Persists limited safe connection metadata (e.g., repository/owner/installation identifiers) to local JSON; atomic writes. | Stores only allowed non-secret fields. |

## C. Data flow

1. **Failure event ingress:** GitHub Actions completes a failed `workflow_run` and sends a webhook to `POST /github/webhook`.
2. **Trust gate:** `webhook_handler.verify_signature` validates HMAC-SHA256 using `GITHUB_WEBHOOK_SECRET`.
3. **Conclusion policy:** `failure_policy` accepts `failure`, `timed_out`, and `startup_failure`; other conclusions are ignored/classified with stable reasons.
4. **Durable dedupe:** `investigation_store` atomically claims the delivery ID in `webhook_deliveries`; duplicates or already-handled deliveries are ignored.
5. **Reconciliation path:** when a webhook was missed, the periodic reconciliation thread (or manual `POST /github/sync`) lists recent runs, applies the same conclusion policy, applies the persisted baseline, and investigates eligible failed runs that have no active/completed investigation.
6. **Metadata preservation:** workflow name, workflow ID, workflow path, event trigger, run attempt, branch, commit SHA, repository, conclusion, and run URL are retained with the investigation.
7. **Evidence collection:** backend fetches workflow run metadata/log context via `github_auth` (installation-scoped token) and retrieves bounded source files at the failing commit.
8. **Ecosystem detection:** `ecosystem` identifies the project language(s) from real paths/manifests/lockfiles and supplies manifest excerpts as project context to Gemini.
9. **Context enrichment:** relevant repository/source context is gathered (bounded) and `failure_memory` retrieves deterministic similar past investigations from SQLite (advisory).
10. **AI diagnosis:** `ai_analyzer` calls the **real Gemini API** and returns structured JSON.
11. **Validation:** backend validates schema, safe paths, and requires evidence to match current logs; affected files are checked against the actual repository inventory and unverified paths are reported rather than invented. The investigation is persisted in SQLite.
12. **UI presentation:** frontend polls/fetches investigations and renders workflow metadata, diagnosis, evidence, affected files, suggested fix, similar failures, retry/recovery state, and unsupported-verification state.
13. **Repair proposal:** on request, Gemini-assisted repair planning produces a minimal patch; `repair_manager` creates an isolated worktree/branch at the failing commit, validates patch paths against the failing commit, and applies changes.
14. **Verification:** `verification_manager` detects the project ecosystem from real files, selects a language-aware runner/command, and runs baseline and repaired verification in restricted Docker containers. Unknown projects return `unsupported`.
15. **Human decision:** user reviews diff/verification and explicitly approves, rejects, or cancels.
16. **Publishing:** if verified and approved, `publish_manager` pushes only the repair branch and creates/recovers a PR (no auto-merge), then fetches PR/CI status.

## D. Mermaid diagrams

### 1. High-level system architecture

```mermaid
flowchart TB
    User[Developer / Reviewer] --> FE[React Frontend\nlocalhost:5173]
    FE -->|REST JSON| BE[FastAPI Backend\n127.0.0.1:8000]

    GH[GitHub App + Actions] -->|workflow_run webhook\nHMAC-SHA256| BE
    GH -->|recent runs for reconciliation| BE
    BE --> GHA[GitHub REST API]
    BE --> GEM[Google Gemini API\nreal integration]
    BE --> SQL[(SQLite\ninvestigations / repairs / webhook_deliveries / app_meta)]

    BE --> FP[failure_policy.py\nconclusion classification]
    BE --> ECO[ecosystem.py\nlanguage detection + context]
    BE --> MEM[failure_memory.py\ndeterministic similarity]
    BE --> RM[repair_manager.py\nGit worktrees + repair branches]
    RM --> LC[Local target repo clone / managed worktrees]
    BE --> VM[verification_manager.py\nlanguage-aware Docker runners]
    VM --> DC[Restricted containers\nnetwork none, limits, selected commands]
    BE --> PM[publish_manager.py\nverified + approved gates]
    PM --> GHA
```

### 2. End-to-end workflow sequence

```mermaid
sequenceDiagram
    autonumber
    participant Dev as Developer
    participant GHActions as GitHub Actions
    participant GH as GitHub Webhook/API
    participant BE as FastAPI Backend
    participant DB as SQLite
    participant AI as Gemini (real)
    participant FE as React Dashboard
    participant Git as Git Worktrees
    participant Doc as Docker
    participant Rev as Human Reviewer

    Dev->>GHActions: Push code
    GHActions->>GHActions: Run workflow
    GHActions-->>GH: Workflow fails
    alt webhook delivered
        GH->>BE: POST /github/webhook (workflow_run)
        BE->>BE: Verify signature + parse metadata
        BE->>DB: Claim delivery ID (durable dedupe)
    else webhook missed
        BE->>GH: Reconciliation lists recent runs
        BE->>DB: Check baseline + decision policy
    end
    alt duplicate/already handled/ineligible
        BE-->>GH: Ignore safely with reason
    else eligible
        BE->>GH: Fetch run metadata/logs
        BE->>BE: Detect ecosystem + gather source evidence
        BE->>DB: Load history / find similar failures
        BE->>AI: Analyze current failure + project context + advisory context
        AI-->>BE: Structured diagnosis
        BE->>BE: Validate schema + evidence + affected files
        BE->>DB: Persist investigation + workflow metadata
        FE->>BE: GET /github/investigations
        BE-->>FE: Investigation + diagnosis
        Rev->>FE: Request repair
        FE->>BE: POST /repairs/propose
        BE->>AI: Generate minimal repair plan
        BE->>Git: Create worktree/branch at failing commit
        BE->>BE: Validate patch paths against failing commit
        Git-->>BE: Actual diff
        BE-->>FE: Repair proposal + diff
        Rev->>FE: Run verification
        FE->>BE: POST /repairs/{id}/verify
        BE->>Doc: Select runner from project files
        BE->>Doc: Baseline selected command
        BE->>Doc: Repaired selected command
        Doc-->>BE: Evidence (unsupported/failed/timeout != verified)
        BE-->>FE: Verification result
        Rev->>FE: Explicit approve
        FE->>BE: POST /repairs/{id}/approve
        Rev->>FE: Publish
        FE->>BE: POST /repairs/{id}/publish
        BE->>BE: Gate: verified + approved + safe branch
        BE->>GH: Push repair branch only
        BE->>GH: Create/recover PR (no auto-merge)
        BE->>GH: Fetch PR/CI status
        BE-->>FE: PR/CI status
    end
```

### 3. Repair verification and publishing flow

```mermaid
flowchart TD
    P[Repair proposed] --> W[Isolated worktree + repair branch\nat failing commit]
    W --> D[Actual diff generated\npatch paths validated]
    D --> V{Run verification?}
    V -- Yes --> S[Select runner from real project files]
    S --> B[Docker baseline command\nrestricted]
    B --> R[Docker repaired command\nrestricted]
    R --> E{Evidence supports fix?}
    E -- No/timeout/unsupported/error --> NV[Not verified\ncannot publish]
    E -- Yes --> OK[Verified]
    OK --> A{Human explicitly approves?}
    A -- No --> AP[Approved state not reached]
    A -- Yes --> G{Publish gates pass?}
    G -- No --> NG[Publish held with reason]
    G -- Yes --> PUSH[Push repair branch only]
    PUSH --> PR[Create or recover PR]
    PR --> CI[Refresh PR/CI status]
    CI --> DONE[PR visible; not auto-merged]
```

## E. Persistence design

### SQLite database
- **Location:** `backend/data/fixpilot.db` by default; overridable with `FIXPILOT_DB_PATH`. The demo workflow uses `backend/data/fixpilot-demo.db`.
- **Engine/settings:** `sqlite3` with `check_same_thread=False`, WAL journal mode, `synchronous=NORMAL`, and targeted busy retry/rollback handling for transient lock contention.

### Main records
- **`investigations`**: persisted investigation payloads (JSON) keyed by investigation reference; includes repository/run/delivery/status/timestamps and preserved workflow metadata (workflow name/ID/path, event, run attempt, branch, commit SHA, run URL) as applicable.
- **`repairs`**: persisted repair proposals and lifecycle state (diff/worktree metadata, verification results, approval/publish/PR status fields as implemented).
- **`webhook_deliveries`**: durable webhook delivery tracking for deduplication and observability (`delivery_id`, event/repo/run metadata, status such as processing/completed/failed, timestamps/error context).
- **`app_meta`**: operational metadata, including `reconciliation_since` (the baseline written by the demo reset tool).

### Duplicate delivery handling
- Delivery IDs are claimed **atomically** before heavy processing.
- Re-deliveries or already handled deliveries are treated as duplicates and ignored safely.
- Stale processing recovery exists to avoid permanent stuck “processing” states in failure/restart scenarios.

### Reconciliation baseline and reset
- The guarded reset tool (`reset_demo_state.py`) deletes investigation rows only from `fixpilot-demo.db` and writes `reconciliation_since` to `app_meta`.
- Reconciliation ignores failed runs older than that baseline, so a reset is not immediately undone by re-importing the same historical runs.
- New workflow runs created after the baseline are still discovered and investigated normally.
- Repairs, webhook delivery records, and repository/GitHub configuration are preserved across a demo reset.

### Restart persistence and in-flight work
- **Persisted in SQLite:** investigations, repairs, webhook delivery records/state, and app metadata needed for durable history, deduplication, retry decisions, and the reconciliation baseline.
- **Process/runtime state:** in-memory caches (for example, GitHub installation token cache/expiry metadata), active FastAPI background tasks, and any in-progress subprocess/Docker/GitHub operations are not guaranteed to survive a process restart.
- **Recovery behavior:** startup recovery and reconciliation identify stale in-progress investigations and retry failed or recovery-required work within configured limits and cooldowns, so an interrupted step is re-triggered rather than resumed mid-operation.

### Relationship between workflow runs and repairs
- An investigation is associated with a failed workflow run (e.g., `owner/repo` + `run_id` / delivery context) and preserves the workflow metadata supplied by GitHub.
- A repository/run can have **multiple independent repair attempts** over time (different repair IDs/lifecycle states), supporting iterative or parallel repair workflows within the selected repository scope.
- An unrecognised or unsupported project ecosystem can still be investigated; it simply cannot be marked Docker-verified, and publishing remains gated by the verification requirement.

## F. Repair lifecycle

1. **Failing commit selection:** repair targets are derived from investigation/run metadata (including `commit_sha` / head SHA context where available).
2. **Isolated worktree creation:** `repair_manager` resolves a validated local clone path and creates a managed Git worktree under the configured worktree root.
3. **Repair branch creation:** a `fixpilot/repair-*` style branch is created at the failing commit (not on the base branch).
4. **Patch planning and path validation:** Gemini-assisted minimal changes are validated (safe paths/actions/constraints); every update path is checked against the failing commit’s real file list and updates to missing files are rejected.
5. **Patch application:** approved plan changes are applied inside the isolated worktree only.
6. **Diff generation:** Git diff/stat is captured and stored/presented for human review.
7. **Verification:** a language-aware Docker runner is selected from the real project files, and baseline vs. repaired verification is recorded. Unsupported projects return an explicit `unsupported` result.
8. **Human approval:** explicit approve action is required; reject/cancel are supported lifecycle actions.
9. **Publishing:** after gates pass (verified + approved), the repair branch is pushed and a PR is created/recovered. No auto-merge.

## G. Verification architecture

Verification is **language-aware**, not a single hardcoded pytest run:

- **Plan detection:** `verification_manager.detect_verification_plan()` inspects real project files and manifests, then selects a supported runner and command family. It never selects a runner from the workflow name.
- **Supported runners:** Python/pytest, Node (npm/pnpm/yarn), Maven, Gradle, Go, Cargo, CMake/Make, .NET, Ruby, PHP, Dart/Flutter, Swift, SBT, and Mix.
- **Pinned images:** each runner family has a pinned default image. Images are overridable for air-gapped environments, but the runner/command selection remains file-based.
- **Explicit unsupported outcome:** if no supported ecosystem is detected, verification returns `supported: false`, status `unsupported`, and reasons such as `verification_unsupported` / `test_command_not_run`. It does **not** fall back to pytest or invent a command.
- **Baseline execution:** runs the selected command against the failing-commit baseline context/worktree.
- **Repaired execution:** runs the same setup and command against the repaired worktree.
- **Docker restrictions (implemented):** `--network none`, memory limit (`512m`), CPU limit (`1.0`), PID limit (`256`), `--security-opt no-new-privileges`; source mounted read-only with an isolated writable copy inside the container workflow.
- **Timeouts/output bounds:** configurable/bounded execution and preparation timeouts; captured output is truncated to safe limits to avoid unbounded payloads.
- **Success criteria:** verification is successful only when the real command ran and the evidence supports the conclusion (baseline reproduced the failure context and repaired execution passed). Failures, timeouts, missing evidence, and unsupported projects are **never** treated as verified.
- **Demonstrated coverage:** the Python repair → baseline/repaired Docker verification → publish path is demonstrated end to end in the recorded run. The other runner families are implemented and selected from real project files; the validation record documents exactly which paths were exercised live.

## H. Generic CI/CD pipeline

### Workflow and run discovery

- **Webhook path:** `POST /github/webhook` accepts `workflow_run` events from the GitHub App.
- **Reconciliation path:** `reconciliation.sync_recent_failed_runs()` lists recent runs for connected repositories (with pagination), applies the shared failure policy, and investigates eligible failed runs with no active/completed investigation.
- **Scheduling:** reconciliation runs on a background thread after startup and then every configured interval; operators can also trigger it with `POST /github/sync`.
- **Bounds:** lookback runs (default 100), maximum investigations per pass (default 10), retry attempts (default 3), failed-retry cooldown (default 900s), stale-investigation threshold (default 900s), and per-investigation timeout (default 300s).

### Workflow metadata preservation

The normalized event and persisted investigation retain GitHub-supplied values, including:

- repository full name and repository ID
- workflow name, workflow ID, and workflow path
- event trigger and run attempt
- branch and commit SHA
- conclusion and run URL
- delivery ID when the run arrived by webhook

These values are displayed in the dashboard and used for repair/verification correlation. No run ID, workflow name, branch, commit SHA, file name, or failure text is hardcoded in the pipeline.

### Failure classification

`failure_policy.py` is the single source of truth used by webhook handling, reconciliation, storage, and the dashboard:

- **Investigated:** `failure`, `timed_out`, `startup_failure`.
- **Not investigated:** `success`, `cancelled`/`canceled`, `skipped`, `neutral`, `stale`, `action_required`, with stable reason codes.

### Ecosystem and source evidence

- `ecosystem.py` detects Python, JavaScript/TypeScript, Java, Kotlin, C/C++, Go, Rust, .NET, Ruby, PHP, Dart/Flutter, Swift, Scala, and Elixir from real paths, manifests, and lockfiles.
- Manifest contents are fetched where available and supplied as bounded project context to Gemini.
- Source retrieval is commit-pinned and bounded; unsupported or binary content is not treated as evidence.
- Gemini's affected files are validated against the retrieved repository inventory. Nonexistent structured paths are removed and reported; conflicting prose paths are warned about without rewriting the prose.

### Capability distinction

| Capability | Generic? | Notes |
|---|---|---|
| Workflow/run discovery and metadata | Yes, within GitHub Actions | Webhook plus reconciliation |
| Failure classification | Yes | One shared policy |
| Ecosystem detection | Yes | 14 ecosystems from real files |
| Source evidence and investigation | Yes | Commit-pinned, bounded, validated |
| Repair planning and isolated diffs | Implemented | Gemini-assisted, path-validated |
| Language-aware verification | Implemented | 14 runner families; Python path demonstrated end to end |
| Runner coverage in this validation | Python end to end | The Python path is demonstrated end to end; every runner family is covered by the ecosystem selection suite |

## I. Historical failure memory

- **Source of truth:** actual persisted SQLite investigation/repair records only.
- **Similarity retrieval:** deterministic matching/ranking in `failure_memory.py` using signals such as failure category, error signatures/messages, normalized text overlap, and affected file/path overlap (with guards and bounds).
- **Ranking/candidate limits:** bounded candidates/results (e.g., max candidates and top-N similar results) to keep responses and prompts manageable.
- **Bounded historical context:** only sanitized, limited snippets/metadata are exposed to the UI and Gemini.
- **Advisory, not authoritative:** historical matches are treated as untrusted hints. Gemini and FixPilot must prioritize current logs/evidence.

## J. API responsibilities

Routes are defined in `backend/main.py`. This table reflects actual route decorators.

| Method | Path | Purpose | State impact |
|---|---|---|---|
| GET | `/health` | Service health/version check. | Read-only. |
| POST | `/analyze` | Analyze provided failure logs/source context via Gemini. | Read-only from DB perspective; performs AI analysis. |
| GET | `/github/repositories` | List accessible GitHub repositories (GitHub App context). | Read-only external/API state. |
| GET | `/github/investigations` | List stored investigations/history for the dashboard. | Read-only. |
| POST | `/github/sync` | Run reconciliation immediately: list recent runs, apply failure policy/baseline, investigate eligible failed runs. | **Changes state** (may create investigations/worktrees/records; consumes GitHub API). |
| GET | `/investigations/{inv_ref:path}/similar-failures` | Return deterministic similar historical failures for an investigation reference. | Read-only. |
| POST | `/repairs/propose` | Propose/generate a repair for an investigation and create isolated repair artifacts. | **Changes state** (creates repair/worktree/records). |
| POST | `/debug/seed-investigation` | Debug-only investigation seeding. Disabled unless `FIXPILOT_ENABLE_DEBUG_ENDPOINTS` is enabled. | **Changes state** when enabled. |
| GET | `/repairs` | List repairs. | Read-only. |
| GET | `/repairs/{repair_id}` | Get a repair record/details. | Read-only. |
| POST | `/repairs/{repair_id}/approve` | Record explicit human approval. | **Changes state**. |
| POST | `/repairs/{repair_id}/reject` | Reject a repair. | **Changes state**. |
| POST | `/repairs/{repair_id}/cancel` | Cancel a repair. | **Changes state**. |
| POST | `/repairs/{repair_id}/publish` | Publish verified+approved repair (push repair branch, create/recover PR). | **Changes external/internal state** (GitHub + records). |
| GET | `/repairs/{repair_id}/pr-status` | Refresh/fetch PR and CI/check status. | Read-heavy; may update stored status metadata. |
| GET | `/debug/github/token-diagnostics` | Safe GitHub token/permission diagnostics (never returns secrets). Disabled unless debug endpoints enabled. | Read-only diagnostics. |
| POST | `/repairs/{repair_id}/verify` | Run Docker baseline/repaired verification. | **Changes state** (verification records/results). |
| POST | `/github/webhook` | Receive GitHub webhook events (expects `workflow_run` failures). | **Changes state** (dedupe/investigation persistence; schedules processing). |

## K. Trust boundaries

| Boundary | Risk | Mitigations |
|---|---|---|
| GitHub → FixPilot webhook | Spoofed/tampered/replayed events | HMAC-SHA256 signature verification, delivery ID, durable dedupe, stale-processing recovery, JSON parsing/validation. |
| GitHub reconciliation → investigations | Re-importing stale history, duplicate work, runaway retries | Shared failure policy, completed/in-progress checks, persisted baseline, attempt limits, cooldowns, per-pass limits, stale recovery. |
| Repository content/logs → backend/Gemini | Prompt injection, misleading logs, malicious repo text | Treat logs/source/history as untrusted data; validate Gemini JSON schema; require evidence to match current logs; validate affected files against the real inventory; redact secrets; bound context sizes. |
| Historical records → current investigation | Stale or incorrect past context influencing decisions | Deterministic retrieval with bounds; labeled advisory/untrusted; current evidence prioritized. |
| Frontend → backend | Unauthorized/unsafe actions, confused UI state | Backend performs validation and owns privileged actions; frontend has no secrets. API and UI access control are supplied by the deployment environment. |
| Repair worktree → base repository | Accidental corruption of main workspace/base branch | Managed Git worktrees, repair branches at failing commit, path/root validation, patch-path validation against the failing commit, cleanup guards, no base-branch push. |
| Verification container → host | Malicious tests or dependency installs affecting host/network | Docker `--network none`, CPU/memory/PID limits, `no-new-privileges`, read-only source mount + isolated writable copy, file-based runner selection, bounded time/output. |
| Unsupported project → verification claim | False confidence or invented test command | Explicit `unsupported` result; no pytest fallback; cannot pass the verified publish gate. |
| Backend → GitHub publish | Unreviewed/wrong publication | Verification + explicit human approval gates, repair-branch-only push, duplicate PR prevention/uncertain-create recovery, no auto-merge. |

## Related documents

- Project overview and setup: [`../README.md`](../README.md)
- Security controls and trust boundaries: [`SECURITY.md`](SECURITY.md)
- Reproducible demo: [`DEMO.md`](DEMO.md)
- Final validation and demo walkthrough: [`FINAL_VALIDATION.md`](FINAL_VALIDATION.md)
- Frontend details: [`../frontend/README.md`](../frontend/README.md)
