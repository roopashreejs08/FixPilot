# FixPilot Frontend

This folder contains the **React + Vite** dashboard for FixPilot. The frontend is an **API-driven UI**: it displays backend data and triggers backend actions, but it does **not** directly call Google Gemini, does **not** perform privileged GitHub operations, and does **not** store GitHub/Gemini credentials.

## What the frontend does

The FixPilot dashboard helps a user:
- View repository/investigation information returned by the backend.
- Inspect failed workflow investigations, including diagnosis details (summary, root cause, evidence, affected files, suggested fixes, and verification steps when available).
- See preserved workflow metadata: workflow name, workflow ID, workflow file, event, run attempt, branch, commit, and run link.
- View deterministic historical/similar failure information when the backend provides it.
- Filter investigations by generic status and search across workflow, repository, branch, run ID, and diagnosis text.
- See real error/recovery banners and explicit verification-unsupported states.
- Propose repairs, review actual repair diffs, and run verification.
- Explicitly approve, reject, or cancel repair proposals.
- Publish verified and approved repairs (backend-gated) and view PR/CI status.

Human approval and backend safety checks remain authoritative. The UI should not be interpreted as automatic merge or automatic trust of AI output.

## Technology stack

| Technology | Purpose |
|---|---|
| React 19 | Component-based UI |
| Vite 8 | Development server and production build tooling |
| JavaScript / JSX | Frontend implementation language |
| `lucide-react` | Icon set used in the dashboard |

Dependencies and scripts are defined in [`package.json`](package.json).

## Frontend folder structure

```text
frontend/
├── README.md
├── package.json
├── package-lock.json
├── vite.config.js
├── eslint.config.js
├── index.html
├── .env.example
└── src/
    ├── main.jsx                  # React entry point
    ├── App.jsx                   # Main dashboard and API interactions
    ├── investigationMapping.js   # Pure status/metadata/filter/affected-file helpers
    ├── investigationMapping.test.js
    ├── App.css                   # Dashboard styles
    └── index.css                 # Base/global styles
```

## Installation

Prerequisites: Node.js and npm.

From the `frontend/` directory:

```powershell
npm install
```

## Environment configuration

Use [`.env.example`](.env.example) as a template.

| Variable | Required? | Purpose |
|---|---:|---|
| `VITE_API_BASE_URL` | Optional | Base URL for the FixPilot backend API. If not set, the app defaults to `http://127.0.0.1:8000` (see `src/App.jsx`). |

Example local value:

```env
VITE_API_BASE_URL=http://127.0.0.1:8000
```

Do not add secrets to frontend environment files. Vite-exposed variables can end up in client-visible builds; FixPilot keeps privileged keys on the backend.

## Development startup

```powershell
npm run dev
```

Vite typically serves the app at `http://localhost:5173` (check the terminal output for the actual URL).

## Production build

```powershell
npm run build
```

Optional local preview after build:

```powershell
npm run preview
```

## Testing

The focused mapping tests use Node's built-in test runner and add no dependencies:

```powershell
npm test
```

Verified result: **16 passed, 0 failed**.

```powershell
npm run build
```

Verified result: production build **succeeds**.

The tests cover status normalization, workflow metadata mapping, search/filter behavior, affected-file merging, recovery/error state mapping, and verification-unsupported display.

## Backend API connection

The frontend communicates with the FastAPI backend using HTTP JSON requests. Backend endpoints used by the current dashboard implementation include:

- `GET /health`
- `GET /github/repositories`
- `GET /github/investigations`
- `GET /investigations/{inv_ref}/similar-failures` (URL-encoded investigation reference)
- `GET /repairs?run_id={run_id}` (load repairs for a selected investigation/run)
- `POST /repairs/propose`
- `POST /repairs/{repair_id}/verify`
- `POST /repairs/{repair_id}/approve`
- `POST /repairs/{repair_id}/reject`
- `POST /repairs/{repair_id}/cancel`
- `POST /repairs/{repair_id}/publish`
- `GET /repairs/{repair_id}/pr-status`

The backend must be running and reachable at `VITE_API_BASE_URL`. Local backend CORS is configured for Vite development origins (`http://localhost:5173`, `http://127.0.0.1:5173` in the current backend configuration).

## Main dashboard features

- **Investigations list/detail:** browse CI failure investigations created from webhook or reconciliation flows.
- **Workflow metadata:** display workflow name, workflow ID, workflow file, event, run attempt, branch, commit, and run link.
- **Status filters and search:** filter by generic status and search workflow/repository/branch/run/diagnosis text.
- **Diagnosis rendering:** show structured AI analysis, classification, confidence, evidence, affected files, and verification steps.
- **Recovery and error banners:** display real backend error/recovery reasons.
- **Verification-unsupported state:** clearly show when no supported project ecosystem was detected instead of implying a test passed.
- **Historical memory view:** display similar past failures when available (advisory only).
- **Repair workflow controls:** propose repair, inspect diff, verify, approve/reject/cancel.
- **Publishing and PR status:** publish verified+approved repairs and refresh PR/CI status.

## Frontend/backend separation

| Concern | Where it happens |
|---|---|
| UI rendering and user interactions | Frontend |
| Gemini API calls and diagnosis validation | Backend (`ai_analyzer.py`) |
| GitHub App auth, webhook verification, GitHub API operations | Backend |
| SQLite persistence and deduplication | Backend |
| Ecosystem detection and workflow metadata preservation | Backend |
| Git worktrees/diffs and repair lifecycle enforcement | Backend |
| Language-aware Docker verification | Backend |
| Publish gating, branch push, PR creation, CI status | Backend |

This separation keeps credentials off the client and ensures safety-critical decisions are enforced server-side.

## Common troubleshooting

| Problem | What to check |
|---|---|
| Frontend loads but data is empty/errors appear | Ensure backend is running at the configured API base URL; check browser network tab and backend logs. |
| CORS or network request blocked | Confirm `VITE_API_BASE_URL` points to the backend and backend CORS allows your frontend origin (local dev defaults are configured). |
| Port 5173 already in use | Vite may choose another port; use the URL shown in the terminal. |
| Build/lint issues after dependency changes | Re-run `npm install`; check Node/npm compatibility; review `eslint.config.js` and Vite output. |
| AI diagnosis/publish actions fail | These are backend-dependent. Check backend environment (GitHub App, Gemini, Docker, webhook config) and backend responses. |

## Related documentation

- Project overview: [`../README.md`](../README.md)
- Architecture: [`../docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md)
- Security: [`../docs/SECURITY.md`](../docs/SECURITY.md)
- Demo guide: [`../docs/DEMO.md`](../docs/DEMO.md)
- Final validation: [`../docs/FINAL_VALIDATION.md`](../docs/FINAL_VALIDATION.md)
