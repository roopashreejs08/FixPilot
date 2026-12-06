# FixPilot Security

This document describes the **actual security controls and safety boundaries** implemented in FixPilot. It is intended to be practical and accurate, not a generic checklist.

> **Status:** FixPilot is designed and validated for **trusted local development and controlled demonstration**. Production hardening — application authentication and authorization, TLS termination, secret management, and network segmentation — is an infrastructure layer around this workspace.

## A. Security objectives

FixPilot aims to:
- Protect credentials (GitHub App private key, installation tokens, Gemini API key, webhook secret).
- Accept only authentic GitHub webhook deliveries and safely recover missed ones.
- Treat repository content, logs, and historical memory as **untrusted inputs** to AI.
- Prevent unsafe file/path and repair operations.
- Isolate repair execution from the base repository.
- Restrict verification execution in Docker and select runners only from real project files.
- Report unsupported verification honestly instead of guessing.
- Require human approval before publishing fixes.
- Back up and verify demo data before any reset.
- Avoid leaking secrets in logs, errors, and API responses.

## B. Credentials and secrets

| Credential / secret | Purpose | Where it should live | Must never be committed/exposed |
|---|---|---|---|
| GitHub App private key | Signs GitHub App JWTs for installation authentication. | Local file referenced by `GITHUB_PRIVATE_KEY_PATH` (backend `.env`). | Private key file contents, key path secrets in public repos, key material in logs. |
| GitHub installation access token | Calls GitHub REST APIs on behalf of the installation. | Cached in backend process memory with expiration metadata (`github_auth.py`); not intentionally persisted to SQLite/logs. | Token values in logs, API responses, DB, git remotes, or command arguments. |
| Gemini API key | Authenticates real Gemini API requests. | `GEMINI_API_KEY` in backend environment/`.env` (local only). | Key value in frontend, logs, commits, screenshots/docs. |
| Webhook secret | Verifies GitHub webhook HMAC signatures. | `GITHUB_WEBHOOK_SECRET` in backend environment/`.env`. | Secret value, raw signature-validation material in logs. |
| Environment files | Local configuration. | `backend/.env`, optional frontend env files (local only). | Real `.env` contents. Use `backend/.env.example` / `frontend/.env.example` placeholders. |

**Implementation notes:**
- `ai_analyzer.py` uses lazy Gemini initialization: backend import/startup does not require `GEMINI_API_KEY`, but **real AI functionality does**.
- `github_auth.py` caches installation tokens in memory only and provides safe diagnostics (`get_safe_token_diagnostics`) that do **not** return token/JWT/private key values.
- `logging_utils.py` redacts common secret patterns (GitHub tokens, API key prefixes, Authorization headers, PEM/JWT-like material, credentialed URLs) and provides `safe_error_payload` helpers.

## C. GitHub permissions

FixPilot uses a GitHub App installed on the selected repository. Configure the App with the minimum permissions needed for its implemented operations:

| Capability area | Access needed | Why |
|---|---|---|
| Actions / workflow runs and logs | Read | Detect failed `workflow_run` events, list/reconcile recent runs, fetch run metadata, and download logs/context for diagnosis. |
| Repository metadata | Read | Validate repository identity and installation scope. |
| Repository contents | Read | Read relevant source/test context at the failing commit for investigation and repair validation. |
| Git refs / contents for publishing | Write (repair branches only) | Push **only the repair branch** after verification and explicit human approval. |
| Pull requests | Read & Write | Create/recover repair PRs, find existing open PRs for the same head branch, and read PR details/status. |
| Checks / commit statuses | Read | Refresh and display PR/check or combined status. |
| Workflows | Read | Read workflow file metadata. Normal operation does not require editing or deleting workflow files. |

**Safety constraints:**
- FixPilot must not push to the base branch.
- FixPilot must not auto-merge PRs.
- Publishing is gated by verification evidence and explicit human approval.
- These are **application-level** safeguards; they are not a replacement for GitHub branch protection, required reviews, or repository admin controls.

## D. Webhook and reconciliation security

- **Signature validation:** `webhook_handler.verify_signature` computes HMAC-SHA256 over the raw payload using `GITHUB_WEBHOOK_SECRET` and compares it with `X-Hub-Signature-256` using constant-time comparison.
- **Delivery IDs:** webhook processing uses GitHub delivery identifiers.
- **Durable deduplication:** `investigation_store.claim_webhook_delivery` atomically claims deliveries in SQLite (`webhook_deliveries`) so duplicates/retries are ignored safely.
- **Stale-processing recovery:** delivery state transitions include handling for stale `processing` records to reduce stuck state after interruptions.
- **Failure handling:** invalid signatures return HTTP 401; malformed/invalid payloads are rejected by parser logic.
- **Shared conclusion policy:** only `failure`, `timed_out`, and `startup_failure` are investigated. `success`, `cancelled`/`canceled`, `skipped`, `neutral`, `stale`, and `action_required` are ignored with stable reason codes.
- **Reconciliation controls:** the GitHub-backed sync uses bounded lookback, a per-pass investigation limit, attempt limits, retry cooldowns, and stale-investigation recovery. It is a recovery mechanism, not an unlimited retry loop.
- **Reconciliation baseline:** the demo reset writes `reconciliation_since` to `app_meta`; reconciliation will not re-import cleared historical runs older than that baseline. New runs after the baseline are still investigated.

## E. AI and prompt-injection safety

- **Untrusted inputs:** repository files, CI logs, webhook-derived text, and historical failure records are treated as untrusted data.
- **Historical context is advisory:** `failure_memory.py` provides bounded, deterministic, sanitized similar-failure context; it is not authoritative and must not override current evidence.
- **Current-evidence priority:** Gemini prompts/validation are designed to prioritize the current failure.
- **Evidence validation:** `ai_analyzer.py` validates structured JSON output and checks that evidence entries correspond to the **current** logs (exact-substring style validation as implemented).
- **Path and output validation:** affected file paths are validated/rejected when unsafe (e.g., absolute paths, POSIX root forms, drive letters, traversal segments, NUL bytes).
- **Bounded retries:** Gemini analysis uses bounded attempts and retry handling for transient/structured-output issues.
- **No blind execution of AI output:** model responses do not directly execute arbitrary commands. Repairs are applied through validated file operations in isolated worktrees; verification uses file-selected runner commands in restricted Docker; publishing requires human approval.

## F. Filesystem and Git safety

- **Path validation:** repair/analysis paths are checked for unsafe forms (absolute, traversal, drive/UNC/POSIX-root patterns where applicable, NUL). `verification_manager` also rejects unsafe/option-style test targets.
- **Repository identity checks:** repair/publish operations resolve and validate repository/worktree targets against investigation metadata and configured local clone mappings.
- **Worktree isolation:** repairs are applied in managed Git worktrees/branches at the failing commit (e.g., `fixpilot/repair-*`), not in the main/base working branch.
- **Managed cleanup restrictions:** cleanup logic includes root-containment/managed-path guards to avoid deleting arbitrary filesystem locations.
- **Repair branch restrictions:** publishing validates branch names and pushes only the repair branch ref (never base branch).
- **Application-level base-branch checks (not GitHub branch protection):** `publish_manager` enforces “no push to base” and verification/approval gates before publishing. These are **application safeguards**, not a substitute for GitHub-side branch protection rules, required reviews, or repository admin controls.

## G. Docker verification security

`verification_manager.py` implements restricted, language-aware verification as **execution safeguards** (not a guarantee against every container escape or host-misconfiguration risk):

- **File-based runner selection:** the runner is selected from actual project files/manifests, never from the workflow name or AI output. Supported families are Python/pytest, Node, Maven, Gradle, Go, Cargo, CMake/Make, .NET, Ruby, PHP, Dart/Flutter, Swift, SBT, and Mix.
- **Pinned images by default:** each runner family has a pinned default image. Image overrides are configuration-controlled and should be reviewed before use.
- **Explicit unsupported result:** if no supported ecosystem is detected, verification returns `unsupported` with reasons such as `verification_unsupported` / `test_command_not_run`. It does not fall back to pytest or execute a guessed command.
- **Network restriction:** containers run with `--network none`.
- **Resource limits:** `--memory 512m`, `--cpus 1.0`, `--pids-limit 256`.
- **Privilege restriction flag:** `--security-opt no-new-privileges`.
- **Filesystem isolation pattern:** source is mounted read-only and copied to an isolated writable working directory inside the container flow.
- **Bounded command choices:** verification commands are selected from implemented runner families; Python tooling additionally validates targeted test paths and rejects option-style/unsafe targets.
- **Bounded execution/output:** verification has timeouts (default/bounded; configurable via env) and output truncation limits.
- **Evidence-based outcome:** a failed, timed-out, incomplete, or unsupported run is not reported as a verified success and cannot pass the publish gate.

## H. Publishing safety

- **Verification required:** repair must be verified by Docker evidence before publish is allowed.
- **Explicit human approval required:** `human_approved`/approval state is enforced; approval is a deliberate action.
- **Repair branch only:** FixPilot pushes `HEAD` to the repair branch ref and never pushes to the base branch.
- **Duplicate PR protection:** checks for existing open PRs for the head branch and handles uncertain-create recovery.
- **No automatic merge:** FixPilot creates/retrieves PR status only; merging is always a human/GitHub action.
- **Git auth handling:** publishing builds GitHub installation-token HTTPS Basic auth for Git and passes it through Git HTTP authentication configuration for the local push operation, aiming to avoid embedding the token in the remote URL. Sensitive auth values should still be treated as high-risk and never logged.

## I. Debug endpoints and logging

- **Debug endpoints are disabled by default.** `main.py` checks `FIXPILOT_ENABLE_DEBUG_ENDPOINTS` before serving:
  - `POST /debug/seed-investigation`
  - `GET /debug/github/token-diagnostics`
- Enable debug endpoints **only in trusted local development**.
- **Structured logging:** JSON-formatted logs with event/component/operation metadata.
- **Redaction:** `logging_utils.py` redacts secrets in messages/structured fields and exception text; safe error payloads avoid leaking sensitive values.
- **Do not rely on redaction alone:** code paths must still avoid intentionally logging secrets.

## J. Database backup and reset safety

`backend/reset_demo_state.py` is a deliberately narrow maintenance tool, not a general data-management utility:

- **Filename guard:** it refuses any database whose filename is not exactly `fixpilot-demo.db`.
- **Original DB protection:** it explicitly refuses `backend/data/fixpilot.db`.
- **Backup first:** it takes an online SQLite backup into `backend/data/backups/` before deleting anything.
- **Backup verification:** it checks backup integrity and row counts before proceeding.
- **Scoped deletion:** it deletes investigation rows only. Repairs/publication evidence, webhook delivery deduplication rows, and GitHub App configuration are preserved.
- **Baseline write:** it records `reconciliation_since` in `app_meta` so periodic reconciliation does not immediately re-import the just-cleared runs.
- **Dry-run support:** `--dry-run` reports what would change without modifying the database.
- **Operator responsibility:** backups are local files; retention, encryption, and off-host copying are deployment responsibilities and are not automated.

## K. Scope boundaries

FixPilot targets trusted local development and controlled demonstration. These are the deliberate edges of that scope:

- **Access control is provided by the environment.** The API and UI assume a trusted operator on a trusted host. Authentication and authorization for untrusted users belong to the deployment layer.
- **Deployment security is infrastructure-level.** TLS termination, a secret manager, network segmentation, hardened CORS, and rate limiting are configured around the service when it is deployed.
- **CORS defaults target local development origins** (`localhost:5173`/`127.0.0.1:5173` in `main.py`).
- **External calls are bounded per operation.** GitHub request/log-download and Git subprocess paths apply retries and timeouts at each call site; a deployment with stricter service-level targets can centralize them in a shared client.
- **Background work is re-triggered, not resumed mid-step.** Stale recovery and reconciliation retries move interrupted work forward; resuming an exact in-flight operation is outside the design.
- **Verification coverage follows the validated path.** The Python repair → verification → publish path is demonstrated end to end. Other language runners are implemented and selected from real files and are exercised by the ecosystem suite.
- **Unsupported verification is terminal by design.** A project with no recognized ecosystem returns `verification_unsupported` and cannot be published as a verified repair.
- **Docker images are part of the trusted execution surface.** Image overrides and preloaded base images are operator-controlled.
- **The demo reset tool is maintenance for `fixpilot-demo.db`,** not a production backup or retention policy.
- **Supply-chain automation is host-owned.** Runners use pinned default images; SBOM generation and runtime vulnerability management belong to the deployment process.

## L. Deployment recommendations

Before exposing FixPilot to untrusted users or deploying publicly:

1. Implement strong **authentication and authorization** for all API/UI actions.
2. Put the backend behind a hardened HTTPS reverse proxy; restrict CORS to trusted origins.
3. Store secrets in a **secret manager** (not plaintext env files on shared hosts); rotate keys/tokens regularly.
4. Run backend and workers with least-privilege OS identities and restricted filesystem access.
5. Use isolated execution environments; keep Docker daemon access tightly controlled.
6. Add rate limiting, request size limits, audit logging, and alerting.
7. Add uniform timeout, retry, and circuit-breaker handling for external APIs and subprocesses.
8. Review GitHub App permissions and install scope (least privilege; selected repos only).
9. Review and pin Docker runner images, dependency sources, and registry access; preload images for air-gapped deployments.
10. Perform security testing (dependency scanning, SAST/DAST, threat modeling for webhook/publish flows).
11. Keep debug endpoints disabled and remove/guard any development-only routes in deployed environments.
12. Protect and back up any database used in a shared environment; do not treat the demo reset tool as a production retention policy.

## Related documents

- Project overview: [`../README.md`](../README.md)
- Architecture: [`ARCHITECTURE.md`](ARCHITECTURE.md)
- Demo guide: [`DEMO.md`](DEMO.md)
- Final validation: [`FINAL_VALIDATION.md`](FINAL_VALIDATION.md)
