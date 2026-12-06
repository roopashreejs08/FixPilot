# FixPilot Demo Guide

This guide describes a **controlled, reproducible demonstration** of FixPilot using the current implementation. It is written for a real demo flow and includes the final verified state, while still requiring you to report only what the UI/API/GitHub/Docker actually show during your own run.

> **Demo video:** <https://www.youtube.com/watch?v=qXqXbJi5Rmo>

> **Important:** Use only the selected repository and a controlled trigger. Do **not** modify or merge PR #1, #2, #3, or #4, do **not** merge anything into `main`, and do **not** push source changes directly to `main`. Never expose credentials. Never fabricate AI outputs, PR numbers, CI results, or success claims.

## A. Demo objective

Demonstrate how FixPilot:
1. Detects a real GitHub Actions workflow failure, by webhook or reconciliation.
2. Creates an investigation from log/metadata/evidence with workflow metadata preserved.
3. Produces a **real Gemini** diagnosis (not mocked), including the detected project ecosystem and validated affected files.
4. Optionally shows deterministic historical failure matches if actual persisted matches exist.
5. Proposes an isolated repair and shows the actual diff.
6. Runs language-aware Docker baseline vs. repaired verification.
7. Requires explicit human approval.
8. Publishes only the repair branch and creates/retrieves a GitHub PR and CI status.
9. Never merges automatically.

## B. Safety conditions

- **Repository scope:** only `roopashreejs08/fixpilot-test-repo` (single selected repository).
- **Branch safety:** use a controlled trigger in the selected repository. The final captured run used `workflow_dispatch` on `main`; do not push source changes to `main` during the demo.
- **Existing PRs are untouchable:** never modify, close, merge, comment on, or push to PR #1, #2, #3, or #4, or their branches.
- **No base-branch writes:** do not push directly to `main`.
- **No fake results:** report only what the UI/API/GitHub/Docker actually show.
- **No secrets in view:** keep `.env`, private keys, webhook secrets, Gemini keys, and tokens out of screen shares/logs/screenshots.
- **Debug endpoints:** keep `FIXPILOT_ENABLE_DEBUG_ENDPOINTS` disabled unless you explicitly need safe local diagnostics and understand the risk.
- **Demo database:** use `fixpilot-demo.db`; never reset or delete `fixpilot.db`.

## C. Prerequisites

### Local services
- Backend running (FastAPI + Uvicorn) at `http://127.0.0.1:8000`.
- Frontend running (Vite) at `http://localhost:5173` (or Vite’s reported local URL).
- Docker Desktop/Engine available for verification.

### Configuration
- `backend/.env` configured with required GitHub App values and `GITHUB_WEBHOOK_SECRET`.
- `GEMINI_API_KEY` configured for **real** diagnosis/repair generation (Gemini is lazy-loaded, but AI features require it).
- GitHub App installed on the selected repository with permissions/events sufficient for webhook delivery, workflow/log reading, and (if publishing) repair branch/PR/check operations.
- Final workflow state: `main` contains only `python-tests.yml`; the demo branch contains `python-tests.yml` and `test-ci.yml`. The old noise workflows were removed and the stale workflow registration was disabled.

### Verification before demo
```powershell
# Backend health
Invoke-RestMethod http://127.0.0.1:8000/health
```
- Confirm frontend loads and can reach the backend (`VITE_API_BASE_URL` or default).
- Confirm Docker works: `docker info`.

### Fresh demo state (verified final procedure)

The final validated demo state was produced with the guarded reset tool:

```powershell
cd backend

# Preview
.\.venv\Scripts\python.exe reset_demo_state.py --dry-run

# Reset investigations only
.\.venv\Scripts\python.exe reset_demo_state.py
```

Result of the reset performed before the final run:

| Check | Result |
|---|---|
| Demo DB investigations immediately after reset | **0** |
| Repair records preserved at reset time | **1** |
| Webhook delivery records | **Preserved** |
| GitHub configuration | **Preserved** |
| SQLite integrity | **ok** |
| Backup created before deletion | **Verified backup present** |
| Reconciliation baseline | **Recorded** |

After the final recorded run, the demo DB contains **1 investigation**, **4 repair records** (two published, one historical, one cancelled), and **6 webhook deliveries**.

The tool only accepts `fixpilot-demo.db`, refuses `fixpilot.db`, verifies the backup before deleting, and records `reconciliation_since` so old runs are not re-imported. New runs created after the baseline are still investigated normally.

## D. Webhook setup

GitHub must be able to reach your backend `POST /github/webhook` endpoint. A plain `localhost` URL is not reachable from GitHub.

### Configure the correct webhook
- FixPilot validates webhooks using the GitHub App webhook secret (`GITHUB_WEBHOOK_SECRET`) and processes **`workflow_run`** events.
- In the normal setup, configure the webhook in the **GitHub App** settings (webhook URL, secret, and `workflow_run` subscription). If you inspect deliveries, check the **GitHub App** webhook delivery log for that App.
- Do not assume a repository webhook and a GitHub App webhook are configured in the same place; verify which webhook source is delivering the `workflow_run` event you expect.

### Recommended approach
1. Start the backend locally.
2. Expose it using a secure tunnel/public endpoint you control (for example, a temporary tunneling tool). **Do not hardcode or rely on an expired tunnel URL.**
3. Set the **GitHub App** webhook URL to:
   ```text
   https://<your-public-endpoint>/github/webhook
   ```
4. Ensure the GitHub App webhook secret matches `GITHUB_WEBHOOK_SECRET`.
5. Ensure the App subscribes to **`workflow_run`** events and is installed on `roopashreejs08/fixpilot-test-repo`.

### Reconciliation fallback

Webhooks can be missed when the backend or tunnel is offline. FixPilot also reconciles through the GitHub API:

- The backend runs reconciliation after startup and then periodically.
- You can trigger it manually:
  ```powershell
  Invoke-RestMethod -Method Post http://127.0.0.1:8000/github/sync
  ```
- Reconciliation applies the same failure policy and respects the reconciliation baseline written by the demo reset.
- A run discovered this way has `source: reconciliation` rather than a webhook delivery ID.

### Verify delivery
- In the **GitHub App** delivery history (and/or the relevant repository delivery view if applicable), confirm the expected `workflow_run` delivery reached FixPilot and received a successful 2xx response.
- If signature validation fails, FixPilot returns HTTP 401; fix the webhook secret mismatch.

## E. Controlled failure

Create a **reversible, deliberate CI failure** in a separate branch of the selected repository. The exact change depends on the repository’s actual workflow and tests, so inspect them first.

### Safe process
1. Create a new demo branch (example name pattern only): `demo/fixpilot-e2e-<date>`.
2. Inspect the repository’s GitHub Actions workflow(s) and tests to find a small, reversible assertion or behavior that will fail CI.
3. Make the minimal change that causes the workflow to fail.
4. Push the demo branch and let GitHub Actions run.
5. Confirm the workflow run fails in GitHub before expecting FixPilot to investigate.

**Do not** modify PR #1, #2, #3, #4, or `main`. Keep the failure easy to revert after the demo.

## F. End-to-end demonstration steps

1. **Workflow failure:** push the controlled change to the demo branch and wait for GitHub Actions to fail.
2. **Webhook delivery:** confirm GitHub sends a `workflow_run` completed/failure event to `/github/webhook` and FixPilot accepts it (signature valid, delivery claimed). If no webhook arrives, use reconciliation and state that clearly.
3. **Investigation creation:** open the frontend and refresh investigations. A new investigation for the failed run should appear with repository, workflow name/ID/path, event, run ID, branch, commit SHA, and run attempt as supplied by GitHub.
4. **Ecosystem detection:** confirm the investigation reflects the ecosystem detected from the repository files. Do not infer the language from the workflow name.
5. **Real Gemini diagnosis:** open the investigation. The diagnosis should come from the **real Gemini API** through the backend. Review summary, failure classification, root cause, evidence, affected files, suggested fix, and verification steps.
6. **Affected-file validation:** confirm affected files exist at the failing commit. If any path is unverified, report the warning; do not repeat invented paths as facts.
7. **Historical failure matching (if present):** check the similar-failures/historical memory area. Only report matches if the backend actually returns them; matches are advisory and based on persisted history.
8. **Repair proposal:** trigger repair proposal for the investigation. FixPilot should generate an isolated worktree/repair branch at the failing commit and show a real diff.
9. **Inspect the diff:** verify the change is minimal and relevant. Confirm no base branch was modified.
10. **Verification plan:** run verification. FixPilot selects a runner from the real project files. If the project is unsupported, report `verification_unsupported`; do not claim a test passed.
11. **Baseline failure:** for a supported project, Docker should execute the selected baseline command against the failing context and reproduce the expected failure (a baseline timeout/error is not a clean success).
12. **Repaired test success:** Docker should execute the repaired command. Only treat this as successful if FixPilot reports verified evidence from the real command.
13. **Human approval:** explicitly approve the repair in the UI/API after reviewing diff and verification.
14. **Repair branch publishing:** publish the approved, verified repair. FixPilot should push **only the repair branch** (never `main`).
15. **Verify intended PR base before/after publish:** confirm the repair PR targets the intended base branch for the demo. Do not assume the base branch is safe from the branch name alone. Auto-merge is never performed.
16. **Pull request creation:** confirm FixPilot creates or recovers a PR for the repair branch. PR #1, #2, #3, and #4 must remain untouched.
17. **PR/CI status refresh:** use the PR status view/endpoint to fetch actual GitHub PR and CI/check status. Report the check state exactly as GitHub returns it.
18. **No merge:** leave the PR open and unmerged. Merging is a separate human decision in GitHub.

## G. Expected outputs (examples, not fabricated values)

You should expect to see *types* of outputs like these—actual IDs, text, and statuses will vary:

- **Investigation record:** repository name, workflow name/ID/path, event, run identifier/attempt, branch, commit SHA, failure status, timestamps, workflow metadata, detected ecosystem, and diagnosis payload.
- **Gemini diagnosis:** structured fields (summary, failure category/root cause, evidence excerpts from logs, affected files with verification status, suggested fix, confidence/verification steps if present).
- **Similar failures:** possibly zero, one, or more advisory matches with reasons/scores/metadata; absence of matches is normal.
- **Repair proposal:** repair ID, target file(s), worktree/repair branch metadata, unified diff/stat, and path-validation result.
- **Verification result:** runner selected from project files, command used, baseline result, repaired result, pass/fail/timeout/unsupported status, bounded logs/output, verified/not-verified conclusion.
- **Approval state:** explicit human-approved status after the approve action.
- **Publish result:** pushed repair branch reference and PR details (URL/number/state) if creation/recovery succeeds.
- **CI status:** GitHub check/combined status as returned at refresh time, exactly as GitHub reports it.

Do **not** pre-fill expected PR numbers, commit SHAs, diagnosis wording, or test pass/fail claims.

### Final validated evidence (reference only)

The final captured run used a genuine failing `Python Tests` run:

| Field | Verified value |
|---|---|
| Run ID | `46361878482` |
| Workflow / ID / path | `Python Tests` / `400341332` / `.github/workflows/python-tests.yml` |
| Event / attempt | `workflow_dispatch` / `1` |
| Branch / commit | `main` / `d93a2a8e33ed48cfd9317d6e9cdb584aafe4d16d` |
| Conclusion | `failure` |
| Investigation source | `webhook` (delivery `7f1393c8-ec81-11f1-8591-cbca64e877ff`) |
| Diagnosis | `test_failure`, high confidence, real Gemini (`google_genai` / `gemini-3.5-flash-lite`) |
| Evidence | `assert calculate_total(10, 3) == 30`, `assert 13 == 30` |
| Affected files | `calculator.py`, `data_processor.py` — `verified`, no unverified files |
| Ecosystem | Python / `pytest`, detected from repository files |
| Repair / PR | `repair_63a9e83807ff` → PR #4, open, never merged |

The nine screenshots in [`assets/`](assets/) are from this run (eight UI captures plus one clean architecture render). An earlier repair attempt in the same investigation was cancelled while Docker was unavailable and was never published. See [`FINAL_VALIDATION.md`](FINAL_VALIDATION.md) for the complete record.

## H. Troubleshooting

| Symptom | Likely cause | What to check |
|---|---|---|
| Webhook not received | GitHub cannot reach backend; wrong webhook URL; tunnel down | Public/tunnel URL, backend running, GitHub App webhook deliveries. |
| HTTP 401 from webhook | Signature mismatch | `GITHUB_WEBHOOK_SECRET` matches GitHub App webhook secret exactly. |
| Duplicate delivery ignored | GitHub retry or repeated delivery ID | Expected behavior; check `webhook_deliveries` handling and logs. |
| Investigation not created | Event ignored (not completed/failure), parsing issue, background error, reconciliation baseline | Backend logs, webhook payload action/conclusion, failure policy reason, run metadata availability, baseline value. |
| Missed webhook | Backend/tunnel offline; GitHub does not retry indefinitely | Run `POST /github/sync`; check reconciliation summary and `source: reconciliation`. |
| Gemini unavailable/config error | Missing/invalid `GEMINI_API_KEY`, model/API/network issue | Backend env, API access, sanitized error in response/logs. |
| GitHub App permission/API errors | Missing App permissions, installation scope, token issues | App installation, permissions/events, safe token diagnostics (debug endpoint only in trusted local dev). |
| Docker unavailable | Docker Desktop/engine not running | `docker info`, Docker service status. |
| Baseline does not reproduce failure | Wrong test target, environment mismatch, non-deterministic workflow issue | Selected runner/command, repo state at failing commit, verification logs. |
| Verification unsupported | No supported project ecosystem detected | Inspect the project files/manifests; this is an intentional terminal outcome, not a test failure. |
| Repaired test fails | Patch incomplete/incorrect, different failure introduced, dependency preparation issue | Diff, repaired worktree state, Docker output, re-run diagnosis/repair if needed. |
| PR creation problem | Permissions, branch push failure, duplicate/uncertain create state | Publish response, GitHub branch/PR list, backend logs. Existing open PR for same head may be recovered. |
| CI checks still running | GitHub checks queued or not configured | Refresh later; do not mark success/failure without actual GitHub status. |

## I. Real versus mocked validation

| Area | How it is validated | Real or mocked? |
|---|---|---|
| Unit/route/state logic | Pytest suites (`test_*`), including ecosystem regressions, webhook parsing, reconciliation, publish logic, analyzer validation, retries | Mostly deterministic; external boundaries often mocked |
| SQLite behaviour | Tests and app use SQLite; tests use temporary DBs/mocks/fixtures as appropriate | Real SQLite engine behaviour in tests, but not your local production DB state |
| Docker verification logic | `verification_manager` and related tests; actual container execution requires Docker | Implementation is real; Python path live-tested, other runners not individually live-validated |
| GitHub API/publish flows | Automated tests can mock GitHub; live demo requires real GitHub App/repo access | **Real in the recorded publish validation**; mocked in many unit tests |
| Gemini diagnosis | Normal tests mock/patch boundaries; `test_ai_analyzer_live.py` is opt-in | **Real in the recorded investigations**; mocked elsewhere |
| End-to-end demo | Controlled run: webhook/reconciliation + backend + Gemini + Docker + GitHub | **Real in the recorded validation runs** |

### Final verification snapshot

| Check | Result |
|---|---|
| Backend regression (live Gemini excluded) | **290 passed, 0 failed** |
| Analyzer-focused suite | **28 passed** |
| Ecosystem regression suite | **27 tests** |
| Frontend tests | **16 passed, 0 failed** |
| Frontend production build | **Successful** |
| Webhook-triggered investigation | **Verified** (`source: webhook`, real Gemini, validated affected files) |
| Demo reset | Verified backup, integrity `ok`, investigations-only deletion |

**Do not present mocked pytest results as evidence that a specific live GitHub/Gemini/Docker run succeeded.** State which run and which evidence you are referring to.

## Related documents

- Setup and overview: [`../README.md`](../README.md)
- Architecture: [`ARCHITECTURE.md`](ARCHITECTURE.md)
- Security and trust boundaries: [`SECURITY.md`](SECURITY.md)
- Final validation: [`FINAL_VALIDATION.md`](FINAL_VALIDATION.md)
