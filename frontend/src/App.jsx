import { useCallback, useEffect, useMemo, useState } from "react";
import "./App.css";
import {
  getAffectedFileDetails,
  getClassificationLabel,
  getConfidence,
  getDiagnosis,
  getInvestigationError,
  getPathWarnings,
  getRecoveryReason,
  getSourceEvidence,
  getStatus,
  getStatusLabel,
  getSuggestedFixPathWarnings,
  getUnverifiedAffectedFiles,
  getVerificationState,
  getWorkflowMetadata,
  filterInvestigations,
  normalizeStatus,
  STATUS_FILTER_OPTIONS,
} from "./investigationMapping";
import {
  Activity,
  AlertCircle,
  AlertTriangle,
  ArrowUpRight,
  Check,
  CheckCircle2,
  ChevronRight,
  CircleHelp,
  Clock3,
  Code2,
  FileCode2,
  GitBranch,
  Link2,
  LoaderCircle,
  LockKeyhole,
  MoreHorizontal,
  RefreshCw,
  Search,
  Settings,
  ShieldAlert,
  ShieldCheck,
  Terminal,
  XCircle,
  Zap,
} from "lucide-react";

const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL || "http://127.0.0.1:8000"
).replace(/\/+$/, "");

const SELECTED_REPOSITORY_KEY = "fixpilot_selected_repository_id";

const ICONS = {
  activity: Activity,
  alert: AlertCircle,
  arrow: ArrowUpRight,
  branch: GitBranch,
  check: Check,
  chevron: ChevronRight,
  clock: Clock3,
  code: Code2,
  file: FileCode2,
  help: CircleHelp,
  lock: LockKeyhole,
  refresh: RefreshCw,
  search: Search,
  settings: Settings,
  shield: ShieldCheck,
  terminal: Terminal,
  zap: Zap,
};

function Icon({ name, size = 18, className = "" }) {
  const IconComponent = ICONS[name] || CircleHelp;

  return (
    <IconComponent
      size={size}
      className={className}
      aria-hidden="true"
      strokeWidth={1.8}
    />
  );
}


async function fetchJson(path, options = {}) {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    headers: {
      Accept: "application/json",
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...options.headers,
    },
  });

  const text = await response.text();
  let data = {};

  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { detail: text };
    }
  }

  if (!response.ok) {
    throw new Error(
      data.detail ||
        data.message ||
        `Request failed with status ${response.status}`
    );
  }

  return data;
}


function getArray(data, ...keys) {
  if (Array.isArray(data)) return data;

  for (const key of keys) {
    if (Array.isArray(data?.[key])) return data[key];
  }

  return [];
}

function getRepositoryId(repository) {
  return String(
    repository?.repository_id ??
      repository?.id ??
      repository?.repo_id ??
      ""
  );
}

function getRepositoryName(repository) {
  return (
    repository?.full_name ||
    repository?.repository_full_name ||
    repository?.name ||
    repository?.repository_name ||
    "Unnamed repository"
  );
}

function getRepositoryOwner(repository) {
  return (
    repository?.owner ||
    repository?.account ||
    repository?.owner_login ||
    getRepositoryName(repository).split("/")[0] ||
    "GitHub account"
  );
}

function formatTimestamp(value) {
  if (!value) return "Time unavailable";

  const date =
    typeof value === "number"
      ? new Date(value < 1e12 ? value * 1000 : value)
      : new Date(value);

  if (Number.isNaN(date.getTime())) return String(value);

  return date.toLocaleString(undefined, {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function initials(value) {
  return String(value || "FP")
    .split(/[\/\s_-]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0].toUpperCase())
    .join("");
}

function getSourceFiles(item) {
  const files =
    item?.source_files_retrieved ||
    item?.retrieved_files ||
    item?.source_files ||
    [];

  return Array.isArray(files) ? files : [];
}

function getSuggestedFixes(item) {
  const diagnosis = getDiagnosis(item);

  const fixes =
    diagnosis?.suggested_fixes ??
    item?.suggested_fixes ??
    diagnosis?.suggested_fix ??
    item?.suggested_fix ??
    [];

  if (Array.isArray(fixes)) {
    return fixes.filter(
      (fix) =>
        (typeof fix === "string" && fix.trim()) ||
        (typeof fix === "object" && fix !== null)
    );
  }

  if (typeof fixes === "string" && fixes.trim()) {
    return [fixes];
  }

  return [];
}

function getVerificationSteps(item) {
  const diagnosis = getDiagnosis(item);

  const steps =
    diagnosis?.verification_steps ??
    item?.verification_steps ??
    diagnosis?.verification_step ??
    [];

  if (Array.isArray(steps)) {
    return steps.filter(
      (step) => typeof step === "string" && step.trim()
    );
  }

  if (typeof steps === "string" && steps.trim()) {
    return [steps];
  }

  return [];
}

function getDiagnosisSummary(item) {
  const diagnosis = getDiagnosis(item);

  return (
    diagnosis?.summary ||
    diagnosis?.root_cause ||
    diagnosis?.explanation ||
    item?.summary ||
    item?.message ||
    ""
  );
}

function getFailureTitle(item) {
  const diagnosis = getDiagnosis(item);

  return (
    diagnosis?.title ||
    diagnosis?.failure_type ||
    diagnosis?.failure_category ||
    item?.failure_title ||
    item?.workflow_name ||
    "Workflow investigation"
  );
}

function getBranch(item) {
  return (
    item?.branch ||
    item?.head_branch ||
    item?.ref ||
    item?.head_branch_name ||
    item?.run_details?.branch ||
    "Not provided"
  );
}

function getCommit(item) {
  return (
    item?.commit_sha ||
    item?.head_sha ||
    item?.commit ||
    item?.head_commit?.id ||
    item?.run_details?.commit_sha ||
    "Not provided"
  );
}

function getWorkflowUrl(item) {
  return (
    item?.run_url ||
    item?.html_url ||
    item?.workflow_url ||
    item?.url ||
    item?.run_details?.html_url ||
    ""
  );
}

function getErrorLines(item) {
  const diagnosis = getDiagnosis(item);
  const evidence = getSourceEvidence(item);

  const candidates = [
    diagnosis?.evidence,
    diagnosis?.log_evidence,
    diagnosis?.error_lines,
    diagnosis?.relevant_logs,
    evidence?.log_lines,
    item?.evidence,
    item?.error_lines,
  ];

  for (const candidate of candidates) {
    if (Array.isArray(candidate)) {
      return candidate.filter(
        (line) => typeof line === "string" && line.trim()
      );
    }

    if (typeof candidate === "string" && candidate.trim()) {
      return candidate.split("\n").filter(Boolean);
    }
  }

  return [];
}

function getSourceContextWarning(item) {
  const warnings = item?.source_discovery_warnings;

  return (
    item?.source_retrieval_error ||
    (Array.isArray(warnings) ? warnings[0] : "") ||
    item?.source_context_warning ||
    ""
  );
}

function getSimilarHistoricalFailures(item) {
  const candidates = [
    item?.similar_historical_failures,
    item?.similarHistoricalFailures,
    item?.historical_memory?.matches,
    item?.historicalMemory?.matches,
  ];
  for (const candidate of candidates) {
    if (Array.isArray(candidate)) {
      return candidate.filter((m) => m && typeof m === "object");
    }
  }
  return [];
}

function hasHistoricalMemoryInfo(item) {
  if (!item || typeof item !== "object") return false;
  if (Array.isArray(item.similar_historical_failures)) return true;
  if (Array.isArray(item.similarHistoricalFailures)) return true;
  const hm = item.historical_memory || item.historicalMemory;
  return !!(hm && typeof hm === "object");
}

function getHealthStatus(health) {
  if (!health) return "checking";

  const value = String(
    health.status || health.state || health.health || ""
  ).toLowerCase();

  if (
    ["ok", "healthy", "online", "ready", "connected", "success"].includes(value)
  ) {
    return "online";
  }

  if (["degraded", "partial", "warning"].includes(value)) {
    return "degraded";
  }

  if (["error", "unhealthy", "offline", "failed"].includes(value)) {
    return "offline";
  }

  return "online";
}

function MetricCard({ label, value, foot, tone, icon, compact = false }) {
  return (
    <article className="metric-card">
      <div className="metric-top">
        <span className="metric-label">{label}</span>
        <span className={`metric-icon ${tone}`}>
          <Icon name={icon} size={17} />
        </span>
      </div>
      <div className={`metric-value ${compact ? "metric-status" : ""}`}>
        {value}
      </div>
      <div className="metric-foot">{foot}</div>
    </article>
  );
}

function StatusPill({ status }) {
  const normalized = normalizeStatus(status);

  return (
    <span className={`status-pill ${normalized}`}>
      {getStatusLabel(normalized)}
    </span>
  );
}

function Sidebar({
  activeSection,
  setActiveSection,
  repositoryCount,
  investigationCount,
  backendStatus,
}) {
  const navigation = [
    { label: "Overview", target: "overview", icon: Activity },
    {
      label: "Repositories",
      target: "repositories",
      icon: GitBranch,
      count: repositoryCount,
    },
    {
      label: "Investigations",
      target: "investigations",
      icon: GitBranch,
      count: investigationCount,
    },
    { label: "Safety", target: "safety", icon: ShieldCheck },
  ];

  function navigate(target) {
    setActiveSection(target);

    document.getElementById(target)?.scrollIntoView({
      behavior: "smooth",
      block: "start",
    });
  }

  return (
    <aside className="sidebar">
      <div className="brand">
        <div className="brand-mark">
          <Zap size={21} />
        </div>
        <div className="brand-name">
          fixpilot<span>.</span>
        </div>
      </div>

      <div className="workspace-label">WORKSPACE</div>

      <nav className="nav-list" aria-label="Main navigation">
        {navigation.map((item) => {
          const NavIcon = item.icon;
          const active = activeSection === item.target;

          return (
            <button
              key={item.target}
              type="button"
              className={`nav-item ${active ? "active" : ""}`}
              onClick={() => navigate(item.target)}
            >
              <NavIcon size={17} />
              <span>{item.label}</span>
              {item.count !== undefined && (
                <span className="nav-count">{item.count}</span>
              )}
            </button>
          );
        })}
      </nav>

      <div className="sidebar-bottom">
        <div className="sidebar-status">
          <span className={`status-dot ${backendStatus}`} />
          <div>
            <strong>Backend API</strong>
            <small>
              {backendStatus === "online"
                ? "Connected"
                : backendStatus === "checking"
                  ? "Checking connection"
                  : backendStatus === "degraded"
                    ? "Partially available"
                    : "Connection unavailable"}
            </small>
          </div>
        </div>

        <div className="sidebar-user">
          <div className="avatar">FP</div>
          <div>
            <strong>FixPilot Agent</strong>
            <small>Local workspace</small>
          </div>
          <MoreHorizontal className="user-menu" size={18} />
        </div>
      </div>
    </aside>
  );
}

function RepositoryPanel({
  repositories,
  selectedId,
  selectedRepo,
  setSelectedId,
  loading,
  error,
  loadRepositories,
}) {
  return (
    <section className="panel repository-panel" id="repositories">
      <div className="panel-header">
        <div>
          <div className="panel-kicker">GitHub INTEGRATION</div>
          <h2>Repositories</h2>
          <p>Select a repository to inspect its investigation history.</p>
        </div>
        <span className="panel-header-icon">
          <Icon name="github" size={18} />
        </span>
      </div>

      <label className="field-label" htmlFor="repository-select">
        SELECT REPOSITORY
      </label>

      {loading ? (
        <div className="state-box">
          <LoaderCircle className="spinner" size={22} />
          <strong>Loading repositories</strong>
          <p>Fetching accessible repositories from your GitHub App.</p>
        </div>
      ) : error ? (
        <div className="state-box">
          <span className="state-symbol">
            <Icon name="alert" size={22} />
          </span>
          <strong>Could not load repositories</strong>
          <p>{error}</p>
          <button
            type="button"
            className="button button-secondary"
            onClick={() => void loadRepositories()}
          >
            Try again
          </button>
          <small>Backend: {API_BASE_URL}</small>
        </div>
      ) : repositories.length === 0 ? (
        <div className="state-box">
          <span className="state-symbol">
            <Icon name="github" size={22} />
          </span>
          <strong>No repositories found</strong>
          <p>
            Install the FixPilot GitHub App on a repository, then refresh this
            list.
          </p>
          <button
            type="button"
            className="button button-secondary"
            onClick={() => void loadRepositories()}
          >
            Refresh list
          </button>
        </div>
      ) : (
        <>
          <select
            id="repository-select"
            className="repository-select"
            value={selectedId}
            onChange={(event) => setSelectedId(event.target.value)}
          >
            {repositories.map((repo, index) => (
              <option
                key={getRepositoryId(repo) || `${getRepositoryName(repo)}-${index}`}
                value={getRepositoryId(repo)}
              >
                {getRepositoryName(repo)}
              </option>
            ))}
          </select>

          <div className="repository-list">
            {repositories.map((repo, index) => {
              const id = getRepositoryId(repo);
              const isSelected = id === selectedId;
              const name = getRepositoryName(repo);
              const visibility = repo.private ? "Private" : "Public";

              return (
                <button
                  type="button"
                  className={`repository-row ${isSelected ? "selected" : ""}`}
                  key={id || `${name}-${index}`}
                  onClick={() => setSelectedId(id)}
                  aria-pressed={isSelected}
                >
                  <span className="repository-avatar">
                    <Icon name="github" size={18} />
                  </span>
                  <span className="repository-row-text">
                    <strong>{name}</strong>
                    <small>{visibility} repository</small>
                  </span>
                  <Icon name="chevron" size={16} />
                </button>
              );
            })}
          </div>
        </>
      )}

      <div className="panel-footer">
        <span>
          <span className="status-dot online" /> GitHub integration
        </span>
        <span>
          {repositories.length}{" "}
          {repositories.length === 1 ? "repository" : "repositories"}
        </span>
      </div>
    </section>
  );
}

function RepositoryDetails({ repository }) {
  if (!repository) {
    return (
      <section className="panel details-panel">
        <div className="panel-header">
          <div>
            <div className="panel-kicker">REPOSITORY DETAILS</div>
            <h2>Configuration</h2>
            <p>Current GitHub repository metadata.</p>
          </div>
        </div>

        <div className="details-empty">
          <span className="state-symbol">
            <Icon name="github" size={22} />
          </span>
          <strong>Select a repository</strong>
          <p>
            Repository metadata will appear here when a repository is selected.
          </p>
        </div>
      </section>
    );
  }

  const name = getRepositoryName(repository);
  const owner = getRepositoryOwner(repository);
  const repoId = getRepositoryId(repository);
  const branch =
    repository.default_branch || repository.defaultBranch || "Not provided";
  const installationId =
    repository.installation_id ??
    repository.installationId ??
    "Not provided";
  const url =
    repository.html_url ||
    repository.htmlUrl ||
    repository.url ||
    `https://github.com/${name}`;

  return (
    <section className="panel details-panel">
      <div className="panel-header">
        <div>
          <div className="panel-kicker">REPOSITORY DETAILS</div>
          <h2>Configuration</h2>
          <p>Current GitHub repository metadata.</p>
        </div>
        <span className="panel-header-icon">
          <Icon name="shield" size={18} />
        </span>
      </div>

      <div className="repo-details">
        <div className="repo-detail-heading">
          <span className="repository-avatar large">
            <Icon name="github" size={22} />
          </span>
          <div>
            <strong>{name}</strong>
            <small>Connected repository</small>
          </div>
        </div>

        <div className="detail-divider" />

        <div className="detail-field">
          <span>Repository ID</span>
          <strong>{repoId || "Not provided"}</strong>
        </div>

        <div className="detail-field">
          <span>Owner / account</span>
          <strong>{owner}</strong>
        </div>

        <div className="detail-field">
          <span>Default branch</span>
          <strong className="branch-value">
            <Icon name="branch" size={14} />
            {branch}
          </strong>
        </div>

        <div className="detail-field">
          <span>Visibility</span>
          <strong>{repository.private ? "Private" : "Public"}</strong>
        </div>

        <div className="detail-field">
          <span>Installation ID</span>
          <strong>{installationId}</strong>
        </div>

        <a
          className="button button-primary repo-link"
          href={url}
          target="_blank"
          rel="noreferrer"
        >
          Open on GitHub <Icon name="arrow" size={15} />
        </a>

        <div className="security-note">
          <Icon name="shield" size={17} />
          <span>
            <strong>Approval-first safety</strong>
            <small>
              This dashboard displays analysis only. It does not apply fixes or
              modify your repository.
            </small>
          </span>
        </div>
      </div>
    </section>
  );
}

function InvestigationList({
  investigations,
  selectedInvestigationId,
  setSelectedInvestigationId,
  searchQuery,
  statusFilter,
}) {
  const filtered = useMemo(
    () =>
      filterInvestigations(investigations, {
        query: searchQuery,
        status: statusFilter,
      }),
    [investigations, searchQuery, statusFilter]
  );

  return (
    <div className="investigation-list">
      {filtered.length === 0 ? (
        <div className="state-box">
          <span className="state-symbol">
            <Icon name="search" size={21} />
          </span>
          <strong>No matching investigations</strong>
          <p>
            Try a different workflow, repository, branch, run ID, or diagnosis
            keyword, or clear the status filter.
          </p>
        </div>
      ) : (
        filtered.map((item, index) => {
          const id = String(
            item.delivery_id || item.run_id || item.id || `investigation-${index}`
          );
          const status = getStatus(item);
          const selected = id === selectedInvestigationId;
          const metadata = getWorkflowMetadata(item);

          return (
            <button
              type="button"
              className={`investigation-row ${selected ? "selected" : ""}`}
              key={`${id}-${index}`}
              onClick={() => setSelectedInvestigationId(id)}
              aria-pressed={selected}
            >
              <span className={`run-status ${status}`}>
                {status === "completed" ? (
                  <CheckCircle2 size={15} />
                ) : status === "failed" ? (
                  <XCircle size={15} />
                ) : status === "incomplete" ? (
                  <AlertTriangle size={15} />
                ) : status === "retrying" ? (
                  <RefreshCw size={15} />
                ) : status === "recovery_required" ? (
                  <AlertCircle size={15} />
                ) : status === "verification_unsupported" ? (
                  <ShieldAlert size={15} />
                ) : status === "cancelled" || status === "timed_out" ? (
                  <XCircle size={15} />
                ) : (
                  <Clock3 size={15} />
                )}
              </span>

              <span className="investigation-row-main">
                <strong>{metadata.workflowName}</strong>
                <small>{metadata.repository}</small>
                <small>
                  Run #{metadata.runId}
                  {String(metadata.runAttempt) !== "1"
                    ? ` (attempt ${metadata.runAttempt})`
                    : ""}
                  {metadata.branch ? ` · ${metadata.branch}` : ""}
                </small>
                <small>
                  {formatTimestamp(
                    item.completed_at ||
                      item.updated_at ||
                      item.created_at ||
                      item.received_at
                  )}
                </small>
              </span>

              <StatusPill status={status} />
            </button>
          );
        })
      )}

      <div className="panel-footer">
        <span>
          <span className="status-dot online" /> Investigation history
        </span>
        <span>
          {filtered.length} of {investigations.length} records
        </span>
      </div>
    </div>
  );
}

function InvestigationReport({ item }) {
  const [repairs, setRepairs] = useState([]);
  const [repairsLoading, setRepairsLoading] = useState(false);
  const [repairBusy, setRepairBusy] = useState(false);
  const [repairError, setRepairError] = useState("");

  const runId = item?.run_id ?? item?.workflow_run_id ?? item?.id;

  const loadRepairs = useCallback(async () => {
    if (!runId) {
      setRepairs([]);
      return;
    }
    setRepairsLoading(true);
    setRepairError("");
    try {
      const data = await fetchJson(`/repairs?run_id=${encodeURIComponent(String(runId))}`);
      setRepairs(getArray(data, "repairs", "items"));
    } catch (err) {
      setRepairError(err?.message || "Could not load repairs");
      setRepairs([]);
    } finally {
      setRepairsLoading(false);
    }
  }, [runId]);

  useEffect(() => {
    void loadRepairs();
  }, [loadRepairs]);

  const latestRepair = repairs[0] || null;

  const proposeRepair = async () => {
    if (!runId) return;
    setRepairBusy(true);
    setRepairError("");
    try {
      await fetchJson("/repairs/propose", {
        method: "POST",
        body: JSON.stringify({ run_id: runId }),
      });
      await loadRepairs();
    } catch (err) {
      setRepairError(err?.message || "Repair proposal failed");
    } finally {
      setRepairBusy(false);
    }
  };

  const repairAction = async (repairId, action) => {
    setRepairBusy(true);
    setRepairError("");
    try {
      await fetchJson(`/repairs/${encodeURIComponent(repairId)}/${action}`, { method: "POST" });
      await loadRepairs();
    } catch (err) {
      setRepairError(err?.message || `Repair ${action} failed`);
    } finally {
      setRepairBusy(false);
    }
  };

  const runVerification = async () => {
    if (!latestRepair?.repair_id) return;
    setRepairBusy(true);
    setRepairError("");
    try {
      const data = await fetchJson(`/repairs/${encodeURIComponent(latestRepair.repair_id)}/verify`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      if (data?.repair) {
        setRepairs((prev) => {
          const rest = prev.filter((r) => r.repair_id !== data.repair.repair_id);
          return [data.repair, ...rest];
        });
      } else {
        await loadRepairs();
      }
    } catch (err) {
      setRepairError(err?.message || "Verification failed");
    } finally {
      setRepairBusy(false);
    }
  };

  const publishRepairToGithub = async () => {
    if (!latestRepair?.repair_id) return;
    setRepairBusy(true);
    setRepairError("");
    try {
      const data = await fetchJson(`/repairs/${encodeURIComponent(latestRepair.repair_id)}/publish`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      const repair = data?.repair_id ? data : data?.repair;
      if (repair?.repair_id) {
        setRepairs((prev) => [repair, ...prev.filter((r) => r.repair_id !== repair.repair_id)]);
      } else {
        await loadRepairs();
      }
      if (repair?.publish_status === 'publish_failed' && repair?.publish_error) setRepairError(repair.publish_error);
    } catch (err) {
      setRepairError(err?.message || "Publish failed");
      await loadRepairs();
    } finally {
      setRepairBusy(false);
    }
  };

  const refreshPrStatus = async () => {
    if (!latestRepair?.repair_id) return;
    setRepairBusy(true);
    setRepairError("");
    try {
      const data = await fetchJson(`/repairs/${encodeURIComponent(latestRepair.repair_id)}/pr-status`);
      if (data?.repair?.repair_id) {
        setRepairs((prev) => [data.repair, ...prev.filter((r) => r.repair_id !== data.repair.repair_id)]);
      } else {
        await loadRepairs();
      }
    } catch (err) {
      setRepairError(err?.message || "Could not refresh PR/CI status");
    } finally {
      setRepairBusy(false);
    }
  };

  if (!item) {
    return (
      <div className="investigation-detail">
        <div className="details-empty">
          <span className="state-symbol">
            <Icon name="activity" size={22} />
          </span>
          <strong>Select an investigation</strong>
          <p>
            Choose a workflow run to view the root-cause report, log evidence,
            retrieved files, and suggested fixes.
          </p>
        </div>
      </div>
    );
  }

  const diagnosis = getDiagnosis(item);
  const evidence = getSourceEvidence(item);
  const files = getSourceFiles(item);
  const affectedFiles = getAffectedFileDetails(item);
  const errorLines = getErrorLines(item);
  const fixes = getSuggestedFixes(item);
  const verificationSteps = getVerificationSteps(item);
  const similarHistorical = getSimilarHistoricalFailures(item);
  const showHistoricalMemory = hasHistoricalMemoryInfo(item);
  const status = getStatus(item);
  const summary = getDiagnosisSummary(item);
  const confidence = getConfidence(item);
  const classification = getClassificationLabel(item);
  const unverifiedAffected = getUnverifiedAffectedFiles(item);
  const pathWarnings = getPathWarnings(item);
  const fixPathWarnings = getSuggestedFixPathWarnings(item);
  const workflowUrl = getWorkflowUrl(item);
  const sourceWarning = getSourceContextWarning(item);
  const metadata = getWorkflowMetadata(item);
  const investigationError = getInvestigationError(item);
  const recoveryReason = getRecoveryReason(item);

  const likelyCause =
    diagnosis?.likely_root_cause ||
    diagnosis?.root_cause ||
    diagnosis?.reason ||
    diagnosis?.explanation ||
    "";

  return (
    <div className="investigation-detail">
      <div className="detail-topline">
        <div>
          <div className="panel-kicker">ROOT-CAUSE REPORT</div>
          <h3>{getFailureTitle(item)}</h3>
        </div>
        <StatusPill status={status} />
      </div>

      {(investigationError || recoveryReason) && (
        <div className="investigation-error">
          <AlertCircle size={17} />
          <div>
            <strong>
              {investigationError
                ? "Investigation error"
                : "Recovery required"}
            </strong>
            {investigationError && <p>{investigationError}</p>}
            {recoveryReason && (
              <p>
                Recovery reason: <code>{recoveryReason}</code>
              </p>
            )}
          </div>
        </div>
      )}

      <div className="workflow-meta" aria-label="Workflow run metadata">
        <div>
          <span>Workflow</span>
          <strong>{metadata.workflowName}</strong>
        </div>
        <div>
          <span>Workflow ID</span>
          <strong>{metadata.workflowId || "Not provided"}</strong>
        </div>
        <div>
          <span>Workflow file</span>
          <strong>
            <code>{metadata.workflowPath || "Not provided"}</code>
          </strong>
        </div>
        <div>
          <span>Repository</span>
          <strong>{metadata.repository}</strong>
        </div>
        <div>
          <span>Run ID</span>
          <strong>{metadata.runId || "Not provided"}</strong>
        </div>
        <div>
          <span>Run attempt</span>
          <strong>{metadata.runAttempt}</strong>
        </div>
        <div>
          <span>Event</span>
          <strong>{metadata.event || "Not provided"}</strong>
        </div>
        <div>
          <span>Branch</span>
          <strong>{metadata.branch || "Not provided"}</strong>
        </div>
        <div>
          <span>Commit</span>
          <strong>
            <code>{String(metadata.commit || "").slice(0, 12) || "Not provided"}</code>
          </strong>
        </div>
      </div>

      {summary && <div className="diagnosis-summary">{summary}</div>}

      <div className="diagnosis-meta">
        <div>
          <span>Classification</span>
          <strong>{classification}</strong>
        </div>
        <div>
          <span>Confidence</span>
          <strong>{confidence}</strong>
        </div>
        <div>
          <span>Branch</span>
          <strong>{getBranch(item)}</strong>
        </div>
        <div>
          <span>Commit</span>
          <strong>{String(getCommit(item)).slice(0, 12)}</strong>
        </div>
      </div>

      {likelyCause && (
        <section className="report-section">
          <h4>
            <Icon name="activity" size={15} />
            Likely root cause
          </h4>
          <p>{likelyCause}</p>
        </section>
      )}

      <section className="report-section">
        <h4>
          <Icon name="file" size={15} />
          Evidence from logs
        </h4>

        {errorLines.length > 0 ? (
          <ul className="evidence-list">
            {errorLines.slice(0, 12).map((line, index) => (
              <li key={index}>
                <code>
                  {typeof line === "string"
                    ? line
                    : line?.message || JSON.stringify(line)}
                </code>
              </li>
            ))}
          </ul>
        ) : (
          <p className="muted-copy">
            {typeof evidence?.summary === "string" && evidence.summary
              ? evidence.summary
              : typeof diagnosis?.log_summary === "string" &&
                  diagnosis.log_summary
                ? diagnosis.log_summary
                : "No structured log evidence was returned for this investigation."}
          </p>
        )}
      </section>

      <section className="report-section">
        <h4>
          <Icon name="code" size={15} />
          Retrieved source files
        </h4>

        {files.length > 0 ? (
          <ul className="file-list">
            {files.map((file, index) => {
              const path =
                typeof file === "string"
                  ? file
                  : file.path || file.filename || file.name || "Unknown file";

              return (
                <li key={`${path}-${index}`}>
                  <Icon name="file" size={14} />
                  <code>{path}</code>
                </li>
              );
            })}
          </ul>
        ) : (
          <p className="muted-copy">
            No repository source files were retrieved for this run.
          </p>
        )}

        <h4 style={{ marginTop: "16px" }}>
          <Icon name="alert" size={15} />
          Likely affected files (AI inferred)
        </h4>

        {affectedFiles.length > 0 ? (
          <ul className="file-list">
            {affectedFiles.map((file, index) => {
              const path =
                typeof file === "string"
                  ? file
                  : file.path || file.file || "Unknown file";

              return (
                <li key={`${path}-${index}`}>
                  <Icon name="file" size={14} />
                  <span>
                    <code>{path}</code>
                    {file?.reason && (
                      <small className="source-note">{file.reason}</small>
                    )}
                  </span>
                </li>
              );
            })}
          </ul>
        ) : (
          <p className="muted-copy">
            No AI-inferred affected files were provided.
          </p>
        )}

        {unverifiedAffected.length > 0 && (
          <small className="source-note">
            Omitted unverified affected-file path(s):{" "}
            {unverifiedAffected.join(", ")}
          </small>
        )}

        {pathWarnings.length > 0 && (
          <ul className="fix-list">
            {pathWarnings.map((warning, index) => (
              <li key={`path-warning-${index}`}>
                <small className="source-note">{warning}</small>
              </li>
            ))}
          </ul>
        )}

        {sourceWarning && (
          <small className="source-note">
            Source retrieval note: {sourceWarning}
          </small>
        )}
      </section>

      <section className="report-section">
        <h4>
          <Icon name="zap" size={15} />
          Suggested fixes
        </h4>

        {fixes.length > 0 ? (
          <ul className="fix-list">
            {fixes.map((fix, index) => (
              <li key={index}>
                {typeof fix === "string"
                  ? fix
                  : fix.description ||
                    fix.change ||
                    fix.suggestion ||
                    fix.fix ||
                    JSON.stringify(fix)}
              </li>
            ))}
          </ul>
        ) : (
          <p className="muted-copy">
            No suggested fixes are available for this report.
          </p>
        )}

        {fixPathWarnings.length > 0 && (
          <small className="source-note">
            Unverified path(s) mentioned in the suggested fix:{" "}
            {fixPathWarnings.join(", ")}. The AI prose is shown unchanged.
          </small>
        )}
      </section>

      <section className="report-section">
        <h4>
          <Icon name="check" size={15} />
          Verification steps
        </h4>

        {verificationSteps.length > 0 ? (
          <ol className="fix-list">
            {verificationSteps.map((step, index) => (
              <li key={index}>{step}</li>
            ))}
          </ol>
        ) : (
          <p className="muted-copy">
            No verification steps are available for this report.
          </p>
        )}
      </section>

      {showHistoricalMemory && (
        <section className="report-section historical-memory-section">
          <h4>
            <Icon name="clock" size={15} />
            Similar past failures
          </h4>
          <p className="muted-copy historical-memory-note">
            Historical matches from previously stored investigations. These are
            advisory only and may not apply to this run.
          </p>
          {similarHistorical && similarHistorical.length > 0 ? (
            <ul className="historical-match-list">
              {similarHistorical.map((match, index) => {
                const outcome =
                  match?.repair_outcome && typeof match.repair_outcome === "object"
                    ? match.repair_outcome
                    : null;
                const reasons = Array.isArray(match?.match_reasons)
                  ? match.match_reasons.filter(Boolean).slice(0, 4)
                  : [];
                const files = Array.isArray(match?.affected_files)
                  ? match.affected_files.filter(Boolean).slice(0, 5)
                  : [];
                const sigs = Array.isArray(match?.error_signatures)
                  ? match.error_signatures.filter(Boolean).slice(0, 2)
                  : [];
                return (
                  <li
                    key={String(match?.investigation_ref || match?.run_id || index)}
                    className="historical-match-card"
                  >
                    <div className="historical-match-head">
                      <strong>
                        {match?.repository || "Repository"} · Run{" "}
                        {match?.run_id ?? "unknown"}
                      </strong>
                      {typeof match?.similarity_score === "number" && (
                        <span className="historical-match-score">
                          Relevance {Math.round(match.similarity_score * 100)}%
                        </span>
                      )}
                    </div>
                    {match?.failure_category && (
                      <p className="historical-match-meta">
                        Category: <code>{String(match.failure_category)}</code>
                      </p>
                    )}
                    {(match?.root_cause_summary || match?.summary) && (
                      <p className="historical-match-summary">
                        {String(match.root_cause_summary || match.summary)}
                      </p>
                    )}
                    {sigs.length > 0 && (
                      <div className="historical-match-meta">
                        <span>Error pattern: </span>
                        <code>{String(sigs[0])}</code>
                      </div>
                    )}
                    {files.length > 0 && (
                      <p className="historical-match-meta">
                        Affected files: {files.join(", ")}
                      </p>
                    )}
                    {reasons.length > 0 && (
                      <p className="historical-match-meta">
                        Why similar: {reasons.join("; ")}
                      </p>
                    )}
                    <p className="historical-match-meta">
                      Outcome:{" "}
                      {match?.verification_outcome === true
                        ? "verified"
                        : match?.verification_outcome === false
                          ? "not verified"
                          : outcome
                            ? "recorded"
                            : "not available"}
                      {outcome?.publish_status
                        ? ` · publish ${String(outcome.publish_status)}`
                        : ""}
                      {outcome?.pr_number ? ` · PR #${outcome.pr_number}` : ""}
                    </p>
                  </li>
                );
              })}
            </ul>
          ) : (
            <p className="muted-copy">
              No similar past failures were found in stored investigation history.
            </p>
          )}
        </section>
      )}

      <section className="report-section repair-panel">
        {(() => {
          const verified =
            latestRepair?.verified === true ||
            latestRepair?.last_verification?.verified === true;
          const isPublished =
            latestRepair?.publish_status === "published" ||
            !!latestRepair?.pr_number ||
            !!latestRepair?.pr_url;
          const humanApproved = latestRepair?.human_approved === true;
          const repairVerification = getVerificationState(latestRepair);
          const terminal = ["rejected", "cancelled", "failed"].includes(
            String(latestRepair?.status || "")
          );
          const canPropose =
            !repairBusy &&
            !repairsLoading &&
            item?.status === "completed" &&
            diagnosis &&
            Object.keys(diagnosis).length > 0;
          const canVerify =
            !repairBusy &&
            !!latestRepair &&
            !isPublished &&
            ["proposed", "approved", "verification_failed", "verified"].includes(
              String(latestRepair?.status || "")
            );
          const canPublish =
            !repairBusy &&
            !!latestRepair &&
            !isPublished &&
            verified &&
            humanApproved &&
            !terminal &&
            latestRepair?.publish_status !== "published";
          const canApprove =
            !repairBusy && !!latestRepair && !isPublished && !humanApproved && !terminal;
          const canReject =
            !repairBusy &&
            !!latestRepair &&
            !isPublished &&
            !["rejected", "cancelled"].includes(String(latestRepair?.status || ""));
          const canCancel =
            !repairBusy &&
            !!latestRepair &&
            !isPublished &&
            !humanApproved &&
            ["proposed", "verification_failed", "verified"].includes(
              String(latestRepair?.status || "")
            );
          const ciState = latestRepair?.ci_status?.state || "";
          const showApprovalNote =
            !!latestRepair?.approval_note &&
            !isPublished &&
            !String(latestRepair.approval_note).includes("no push/PR performed");
          const showLegacyApprovalNote =
            !!latestRepair?.approval_note &&
            !isPublished &&
            String(latestRepair.approval_note).includes("no push/PR performed");
          const checkRuns = Array.isArray(latestRepair?.ci_status?.check_runs)
            ? latestRepair.ci_status.check_runs
            : [];
          const statusContexts = Array.isArray(latestRepair?.ci_status?.statuses)
            ? latestRepair.ci_status.statuses
            : [];
          return (
            <>
              <div className="repair-header">
                <h4 style={{ margin: 0 }}>
                  <Icon name="code" size={15} />
                  Repair, verification & publishing
                </h4>
                <div className="repair-actions">
                  <button
                    type="button"
                    className="button button-secondary"
                    onClick={proposeRepair}
                    disabled={!canPropose}
                  >
                    {repairBusy ? "Working..." : "Propose repair"}
                  </button>
                  <button
                    type="button"
                    className="button button-secondary"
                    onClick={() => void runVerification()}
                    disabled={!canVerify}
                    title="Runs allowlisted tests in a restricted Docker container"
                  >
                    Run verification
                  </button>
                  {!isPublished && (
                    <button
                      type="button"
                      className="button button-primary"
                      onClick={() => void publishRepairToGithub()}
                      disabled={!canPublish}
                      title="Requires Docker verification evidence and explicit human approval"
                    >
                      {latestRepair?.publish_status === "publish_failed"
                        ? "Retry publish"
                        : "Publish pull request"}
                    </button>
                  )}
                  <button
                    type="button"
                    className="button button-secondary"
                    onClick={() => void refreshPrStatus()}
                    disabled={repairBusy || !latestRepair?.repair_id}
                  >
                    Refresh PR & CI
                  </button>
                  <button
                    type="button"
                    className="button button-secondary"
                    onClick={() => void loadRepairs()}
                    disabled={repairBusy || repairsLoading}
                  >
                    Refresh
                  </button>
                </div>
              </div>
              <p className="muted-copy" style={{ marginTop: 0 }}>
                Repairs run in isolated worktrees and are Docker-verified against the
                original failing commit. Publishing requires{" "}
                <strong>verification evidence and explicit human approval</strong>, pushes
                only the repair branch (never the base branch), creates a real pull
                request through the backend GitHub integration, and never auto-merges.
              </p>
              {repairError && (
                <p className="muted-copy" style={{ color: "#fca5a5" }}>
                  {repairError}
                </p>
              )}
              {repairsLoading && !latestRepair && (
                <p className="muted-copy">Loading repairs...</p>
              )}
              {!repairsLoading && !latestRepair && !repairError && (
                <p className="muted-copy">No repair proposed yet for this run.</p>
              )}
              {latestRepair && (
                <div>
                  <div
                    style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}
                  >
                    <strong>{latestRepair.title || "Proposed repair"}</strong>
                    <span className={`repair-status ${latestRepair.status || "unknown"}`}>
                      {latestRepair.status || "unknown"}
                    </span>
                    {verified && <span className="repair-status approved">verified</span>}
                    {repairVerification.unsupported && (
                      <span className="repair-status rejected">
                        verification unsupported
                      </span>
                    )}
                    {humanApproved && (
                      <span className="repair-status approved">human-approved</span>
                    )}
                    {latestRepair.publish_status && (
                      <span
                        className={`repair-status ${
                          latestRepair.publish_status === "published"
                            ? "approved"
                            : latestRepair.publish_status === "publish_failed"
                              ? "rejected"
                              : "pending"
                        }`}
                      >
                        publish: {latestRepair.publish_status}
                      </span>
                    )}
                    {latestRepair.pr_state === "merged" && (
                      <span className="repair-status approved">merged</span>
                    )}
                  </div>
                  {latestRepair.rationale && (
                    <p className="muted-copy">{latestRepair.rationale}</p>
                  )}
                  <div className="repair-meta">
                    <div>
                      <span>Repair ID</span>
                      <strong>
                        <code>{latestRepair.repair_id}</code>
                      </strong>
                    </div>
                    <div>
                      <span>Branch</span>
                      <strong>
                        <code>{latestRepair.branch || "—"}</code>
                      </strong>
                    </div>
                    <div>
                      <span>Base branch</span>
                      <strong>
                        <code>{latestRepair.base_branch || "—"}</code>
                      </strong>
                    </div>
                    <div>
                      <span>Base commit</span>
                      <strong>
                        <code>{String(latestRepair.commit_sha || "").slice(0, 12) || "—"}</code>
                      </strong>
                    </div>
                    <div>
                      <span>Worktree</span>
                      <strong>
                        <code>{latestRepair.worktree_path || "—"}</code>
                      </strong>
                    </div>
                    <div>
                      <span>Verify attempts</span>
                      <strong>{latestRepair.verification_attempts ?? 0}</strong>
                    </div>
                    <div>
                      <span>Publish attempts</span>
                      <strong>{latestRepair.publish_attempts ?? 0}</strong>
                    </div>
                  </div>

                  {(isPublished ||
                    latestRepair.publish_error ||
                    latestRepair.publish_message ||
                    latestRepair.publish_status) && (
                    <div className="report-section" style={{ marginTop: 12 }}>
                      <h4>Pull request & CI status</h4>
                      {latestRepair.pr_url && (
                        <p>
                          <a
                            className="button button-secondary"
                            href={latestRepair.pr_url}
                            target="_blank"
                            rel="noreferrer"
                          >
                            Open PR #{latestRepair.pr_number}{" "}
                            <Icon name="arrow" size={15} />
                          </a>
                        </p>
                      )}
                      <div className="repair-meta">
                        <div>
                          <span>PR state</span>
                          <strong>
                            {latestRepair.pr_state ||
                              (latestRepair.pr_number ? "open (refresh for latest)" : "—")}
                          </strong>
                        </div>
                        <div>
                          <span>Head SHA</span>
                          <strong>
                            <code>
                              {String(
                                latestRepair.pr_head_sha || latestRepair.head_sha || ""
                              ).slice(0, 12) || "—"}
                            </code>
                          </strong>
                        </div>
                        <div>
                          <span>Published at</span>
                          <strong>
                            {latestRepair.published_at
                              ? formatTimestamp(latestRepair.published_at)
                              : "—"}
                          </strong>
                        </div>
                        <div>
                          <span>Aggregate CI/check state</span>
                          <strong>{ciState || "not available (refresh PR & CI)"}</strong>
                        </div>
                      </div>
                      {latestRepair.publish_message && (
                        <p className="muted-copy" style={{ color: "#86efac" }}>
                          {latestRepair.publish_message}
                        </p>
                      )}
                      {isPublished && (
                        <p className="muted-copy">
                          {latestRepair.pr_url
                            ? "Repair branch was pushed and the pull request was created through the backend. Review the PR on GitHub; merge remains a human decision."
                            : "Publishing completed according to backend state. Use Refresh PR & CI to load the latest pull request details."}
                        </p>
                      )}
                      {latestRepair.publish_error && (
                        <p className="muted-copy" style={{ color: "#fca5a5" }}>
                          Publish error: {latestRepair.publish_error}
                        </p>
                      )}
                      {checkRuns.length > 0 && (
                        <>
                          <h4 style={{ margin: "10px 0 6px" }}>Check runs</h4>
                          <ul className="file-list">
                            {checkRuns.slice(0, 20).map((c, i) => {
                              const label = [c.status, c.conclusion]
                                .filter(Boolean)
                                .join(" / ");
                              return (
                                <li key={`${c.name || "check"}-${i}`}>
                                  <Icon name="activity" size={14} />
                                  <span>
                                    <strong>{c.name || "Check"}</strong>{" "}
                                    <small className="source-note">
                                      {label || "status unavailable"}
                                    </small>
                                    {c.html_url ? (
                                      <>
                                        {" "}
                                        <a
                                          href={c.html_url}
                                          target="_blank"
                                          rel="noreferrer"
                                        >
                                          details
                                        </a>
                                      </>
                                    ) : null}
                                  </span>
                                </li>
                              );
                            })}
                          </ul>
                        </>
                      )}
                      {statusContexts.length > 0 && (
                        <>
                          <h4 style={{ margin: "10px 0 6px" }}>Commit status contexts</h4>
                          <ul className="file-list">
                            {statusContexts.slice(0, 12).map((s, i) => (
                              <li key={`${s.context || "ctx"}-${i}`}>
                                <Icon name="check" size={14} />
                                <span>
                                  <strong>{s.context || "Status"}</strong>{" "}
                                  <small className="source-note">
                                    {s.state || "unknown"}
                                    {s.description ? ` - ${s.description}` : ""}
                                  </small>
                                </span>
                              </li>
                            ))}
                          </ul>
                        </>
                      )}
                      {!isPublished &&
                        checkRuns.length === 0 &&
                        statusContexts.length === 0 &&
                        latestRepair.pr_number && (
                          <p className="muted-copy">
                            No check details returned yet. Use Refresh PR & CI to retrieve
                            the latest results.
                          </p>
                        )}
                      {latestRepair.ci_status_error && (
                        <p className="muted-copy">
                          CI status note: {latestRepair.ci_status_error}
                        </p>
                      )}
                    </div>
                  )}

                  {Array.isArray(latestRepair.files_changed) &&
                    latestRepair.files_changed.length > 0 && (
                      <div className="report-section" style={{ marginTop: 8 }}>
                        <h4 style={{ marginBottom: 6 }}>Files changed</h4>
                        <ul className="file-list">
                          {latestRepair.files_changed.map((f, i) => (
                            <li key={`${f}-${i}`}>
                              <Icon name="file" size={14} />
                              <code>{f}</code>
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                  {latestRepair.diff && (
                    <div>
                      <h4 style={{ margin: "10px 0 6px" }}>Actual diff</h4>
                      <div className="diff-box">
                        <pre>{latestRepair.diff}</pre>
                      </div>
                    </div>
                  )}
                  {latestRepair.diff_stat && (
                    <pre
                      className="muted-copy"
                      style={{ whiteSpace: "pre-wrap", marginTop: 8 }}
                    >
                      {latestRepair.diff_stat}
                    </pre>
                  )}
                  {latestRepair.last_verification && (
                    <div className="report-section" style={{ marginTop: 12 }}>
                      <h4>Verification (Docker, isolated)</h4>
                      <div className="repair-meta">
                        <div>
                          <span>Command (allowlisted)</span>
                          <strong>
                            <code>
                              {latestRepair.last_verification.command?.display ||
                                latestRepair.last_verification.command?.command_id ||
                                "—"}
                            </code>
                          </strong>
                        </div>
                        <div>
                          <span>Image</span>
                          <strong>
                            <code>
                              {latestRepair.last_verification.baseline?.image ||
                                latestRepair.last_verification.repaired?.image ||
                                "—"}
                            </code>
                          </strong>
                        </div>
                        <div>
                          <span>Verified</span>
                          <strong>{String(latestRepair.last_verification.verified)}</strong>
                        </div>
                        <div>
                          <span>Verification status</span>
                          <strong>
                            {latestRepair.last_verification.status ||
                              repairVerification.status ||
                              "—"}
                          </strong>
                        </div>
                        <div>
                          <span>Timeout</span>
                          <strong>{latestRepair.last_verification.timeout_seconds}s</strong>
                        </div>
                      </div>
                      {repairVerification.unsupported && (
                        <div className="verification-unsupported-note">
                          <ShieldAlert size={16} />
                          <div>
                            <strong>Verification unsupported</strong>
                            <p>
                              {repairVerification.reason ||
                                "No supported test runner was detected for this project."}{" "}
                              No test command was executed, so this repair is not
                              verified.
                            </p>
                          </div>
                        </div>
                      )}
                      <div className="diagnosis-meta">
                        <div>
                          <span>Baseline (failing commit)</span>
                          <strong>
                            {latestRepair.last_verification.baseline?.status}{" "}
                            {latestRepair.last_verification.baseline?.exit_code !== null &&
                            latestRepair.last_verification.baseline?.exit_code !== undefined
                              ? `(exit ${latestRepair.last_verification.baseline.exit_code})`
                              : ""}
                            {latestRepair.last_verification.baseline?.timed_out
                              ? " (timeout)"
                              : ""}
                          </strong>
                        </div>
                        <div>
                          <span>Repaired (worktree)</span>
                          <strong>
                            {latestRepair.last_verification.repaired?.status}{" "}
                            {latestRepair.last_verification.repaired?.exit_code !== null &&
                            latestRepair.last_verification.repaired?.exit_code !== undefined
                              ? `(exit ${latestRepair.last_verification.repaired.exit_code})`
                              : ""}
                            {latestRepair.last_verification.repaired?.timed_out
                              ? " (timeout)"
                              : ""}
                          </strong>
                        </div>
                        <div>
                          <span>Comparison</span>
                          <strong>
                            {latestRepair.last_verification.comparison?.fix_verified
                              ? "fix verified"
                              : latestRepair.last_verification.comparison?.improved
                                ? "improved"
                                : "not verified"}
                          </strong>
                        </div>
                      </div>
                      <h4 style={{ margin: "10px 0 6px" }}>Baseline output</h4>
                      <div className="diff-box">
                        <pre>
                          {(latestRepair.last_verification.baseline?.stdout || "") +
                            (latestRepair.last_verification.baseline?.stderr
                              ? "\n" + latestRepair.last_verification.baseline.stderr
                              : "") || "(no output)"}
                        </pre>
                      </div>
                      <h4 style={{ margin: "10px 0 6px" }}>Repaired output</h4>
                      <div className="diff-box">
                        <pre>
                          {(latestRepair.last_verification.repaired?.stdout || "") +
                            (latestRepair.last_verification.repaired?.stderr
                              ? "\n" + latestRepair.last_verification.repaired.stderr
                              : "") || "(no output)"}
                        </pre>
                      </div>
                    </div>
                  )}
                  {latestRepair.error && (
                    <p className="muted-copy" style={{ color: "#fca5a5" }}>
                      Error: {latestRepair.error}
                    </p>
                  )}
                  {showApprovalNote && (
                    <p className="muted-copy" style={{ color: "#86efac" }}>
                      {latestRepair.approval_note}
                    </p>
                  )}
                  {showLegacyApprovalNote && !isPublished && (
                    <p className="muted-copy" style={{ color: "#86efac" }}>
                      Human approval is recorded in backend state. Publishing still requires
                      Docker verification evidence and an explicit publish action.
                    </p>
                  )}
                  {isPublished && !latestRepair.publish_error && (
                    <p className="muted-copy" style={{ color: "#86efac" }}>
                      This repair has been published. Post-publication review and merge
                      controls remain in GitHub (human decision required).
                    </p>
                  )}
                  {!isPublished && (
                    <div className="repair-actions">
                      <button
                        type="button"
                        className="button button-success"
                        disabled={!canApprove}
                        onClick={() => void repairAction(latestRepair.repair_id, "approve")}
                      >
                        Approve (human)
                      </button>
                      <button
                        type="button"
                        className="button button-danger"
                        disabled={!canReject}
                        onClick={() => void repairAction(latestRepair.repair_id, "reject")}
                      >
                        Reject
                      </button>
                      <button
                        type="button"
                        className="button button-secondary"
                        disabled={!canCancel}
                        onClick={() => void repairAction(latestRepair.repair_id, "cancel")}
                      >
                        Cancel
                      </button>
                    </div>
                  )}
                </div>
              )}
            </>
          );
        })()}
      </section>

      {workflowUrl && (
        <a
          className="button button-secondary github-run-link"
          href={workflowUrl}
          target="_blank"
          rel="noreferrer"
        >
          View workflow run on GitHub <Icon name="arrow" size={15} />
        </a>
      )}

      <div className="report-timestamp">
        <Clock3 size={13} />
        Received{" "}
        {formatTimestamp(item.received_at || item.created_at || item.timestamp)}
        {item.completed_at &&
          ` • completed ${formatTimestamp(item.completed_at)}`}
      </div>
    </div>
  );
}

function App() {
  const [repositories, setRepositories] = useState([]);
  const [selectedId, setSelectedIdState] = useState(
    () => localStorage.getItem(SELECTED_REPOSITORY_KEY) || ""
  );
  const [investigations, setInvestigations] = useState([]);
  const [selectedInvestigationId, setSelectedInvestigationId] = useState("");
  const [loading, setLoading] = useState(true);
  const [investigationsLoading, setInvestigationsLoading] = useState(true);
  const [error, setError] = useState("");
  const [investigationError, setInvestigationError] = useState("");
  const [health, setHealth] = useState(null);
  const [healthError, setHealthError] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [activeSection, setActiveSection] = useState("overview");
  const [lastRefreshed, setLastRefreshed] = useState(null);

  const setSelectedId = useCallback((value) => {
    const nextId = String(value || "");
    setSelectedIdState(nextId);

    if (nextId) {
      localStorage.setItem(SELECTED_REPOSITORY_KEY, nextId);
    } else {
      localStorage.removeItem(SELECTED_REPOSITORY_KEY);
    }
  }, []);

  const selectedRepo = useMemo(
    () =>
      repositories.find((repo) => getRepositoryId(repo) === String(selectedId)) ||
      null,
    [repositories, selectedId]
  );

  const selectedInvestigation = useMemo(
    () =>
      investigations.find(
        (item, index) =>
          String(
            item.delivery_id ||
              item.run_id ||
              item.id ||
              `investigation-${index}`
          ) === selectedInvestigationId
      ) ||
      investigations[0] ||
      null,
    [investigations, selectedInvestigationId]
  );

  const loadRepositories = useCallback(async () => {
    setLoading(true);
    setError("");

    try {
      const data = await fetchJson("/github/repositories");
      const list = getArray(data, "repositories", "items", "data");

      setRepositories(list);

      const savedId = localStorage.getItem(SELECTED_REPOSITORY_KEY);
      const savedExists = list.some(
        (repo) => getRepositoryId(repo) === String(savedId || "")
      );

      if (savedExists) {
        setSelectedIdState(String(savedId));
      } else if (list.length > 0) {
        const firstId = getRepositoryId(list[0]);
        setSelectedIdState(firstId);

        if (firstId) {
          localStorage.setItem(SELECTED_REPOSITORY_KEY, firstId);
        }
      } else {
        setSelectedIdState("");
        localStorage.removeItem(SELECTED_REPOSITORY_KEY);
      }
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Could not load repositories."
      );
    } finally {
      setLoading(false);
    }
  }, []);

  const loadInvestigations = useCallback(async () => {
    setInvestigationsLoading(true);
    setInvestigationError("");

    try {
      const data = await fetchJson("/github/investigations");
      const list = getArray(data, "investigations", "items", "records", "data");

      setInvestigations(list);
      setLastRefreshed(new Date().toISOString());

      setSelectedInvestigationId((current) => {
        const stillExists = list.some((item, index) => {
          const id = String(
            item.delivery_id ||
              item.run_id ||
              item.id ||
              `investigation-${index}`
          );

          return id === current;
        });

        if (stillExists) return current;

        const first = list[0];
        return first
          ? String(
              first.delivery_id ||
                first.run_id ||
                first.id ||
                "investigation-0"
            )
          : "";
      });
    } catch (err) {
      setInvestigationError(
        err instanceof Error ? err.message : "Could not load investigations."
      );
    } finally {
      setInvestigationsLoading(false);
    }
  }, []);

  const loadHealth = useCallback(async () => {
    setHealthError("");

    try {
      const data = await fetchJson("/health");
      setHealth(data);
    } catch (err) {
      setHealth(null);
      setHealthError(
        err instanceof Error ? err.message : "Backend health check failed."
      );
    }
  }, []);

  const refreshAll = useCallback(async () => {
    await Promise.allSettled([
      loadRepositories(),
      loadInvestigations(),
      loadHealth(),
    ]);
  }, [loadRepositories, loadInvestigations, loadHealth]);

  useEffect(() => {
    void refreshAll();
  }, [refreshAll]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      void loadInvestigations();
      void loadHealth();
    }, 15000);

    return () => window.clearInterval(timer);
  }, [loadInvestigations, loadHealth]);

  useEffect(() => {
    const sections = ["overview", "repositories", "investigations", "safety"];
    const observer = new IntersectionObserver(
      (entries) => {
        const visible = entries
          .filter((entry) => entry.isIntersecting)
          .sort((a, b) => b.intersectionRatio - a.intersectionRatio)[0];

        if (visible) setActiveSection(visible.target.id);
      },
      { rootMargin: "-15% 0px -65% 0px", threshold: [0, 0.1, 0.25] }
    );

    sections.forEach((id) => {
      const element = document.getElementById(id);
      if (element) observer.observe(element);
    });

    return () => observer.disconnect();
  }, []);

  const backendStatus = getHealthStatus(health);

  const completedCount = investigations.filter(
    (item) => getStatus(item) === "completed"
  ).length;

  const attentionCount = investigations.filter((item) =>
    ["failed", "incomplete", "recovery_required", "retrying"].includes(
      getStatus(item)
    )
  ).length;

  const investigationCount = investigations.length;

  return (
    <div className="app-shell">
      <Sidebar
        activeSection={activeSection}
        setActiveSection={setActiveSection}
        repositoryCount={repositories.length}
        investigationCount={investigationCount}
        backendStatus={backendStatus}
      />

      <main className="main-content" id="overview">
        <header className="topbar">
          <div className="breadcrumb">
            Workspace <ChevronRight size={13} /> <span>Overview</span>
          </div>

          <div className="topbar-right">
            <div className="environment-pill">
              <span className={`status-dot ${backendStatus}`} />
              LOCAL ENVIRONMENT
            </div>
            <div className="top-avatar">FP</div>
          </div>
        </header>

        <section className="page-heading">
          <div>
            <div className="eyebrow">
              <span className="eyebrow-line" />
              AUTONOMOUS ENGINEERING
            </div>

            <h1>
              Your CI/CD, <span>on autopilot.</span>
            </h1>

            <p className="page-subtitle">
              Investigate workflow failures, inspect evidence, and review
              AI-generated root-cause analysis.
            </p>
          </div>

          <button
            type="button"
            className="button button-secondary"
            onClick={() => void refreshAll()}
            disabled={loading || investigationsLoading}
          >
            <Icon name="refresh" size={15} />
            Refresh data
          </button>
        </section>

        {healthError && (
          <div className="error-banner">
            <AlertCircle size={19} />
            <div>
              <strong>Backend connection unavailable</strong>
              <p>
                {healthError}. Make sure the FastAPI backend is running at{" "}
                {API_BASE_URL}.
              </p>
              <button
                type="button"
                className="button button-secondary"
                onClick={() => void loadHealth()}
              >
                Retry connection
              </button>
            </div>
          </div>
        )}

        <section className="metric-grid" aria-label="Dashboard metrics">
          <MetricCard
            label="CONNECTED REPOSITORIES"
            value={loading ? "—" : repositories.length}
            foot="Available through GitHub App"
            tone="purple"
            icon="github"
          />

          <MetricCard
            label="INVESTIGATION RECORDS"
            value={investigationsLoading ? "—" : investigationCount}
            foot={
              investigationsLoading
                ? "Webhook investigation history"
                : `${attentionCount} need attention · webhook history`
            }
            tone="blue"
            icon="activity"
          />

          <MetricCard
            label="COMPLETED ANALYSES"
            value={investigationsLoading ? "—" : completedCount}
            foot="Results returned by the backend"
            tone="green"
            icon="check"
          />

          <MetricCard
            label="BACKEND STATUS"
            value={
              backendStatus === "online"
                ? "Online"
                : backendStatus === "checking"
                  ? "Checking"
                  : backendStatus === "degraded"
                    ? "Degraded"
                    : "Offline"
            }
            foot={health?.service || "FastAPI service"}
            tone="orange"
            icon="shield"
            compact
          />
        </section>

        <div className="content-grid">
          <RepositoryPanel
            repositories={repositories}
            selectedId={selectedId}
            selectedRepo={selectedRepo}
            setSelectedId={setSelectedId}
            loading={loading}
            error={error}
            loadRepositories={loadRepositories}
          />

          <RepositoryDetails repository={selectedRepo} />
        </div>

        <section className="panel investigations-panel" id="investigations">
          <div className="panel-header investigation-header">
            <div>
              <div className="panel-kicker">AUTOMATED FAILURE ANALYSIS</div>
              <h2>Investigations</h2>
              <p>
                Failed workflow runs, retrieved source files, and evidence used
                by FixPilot.
              </p>
            </div>

            <div className="investigation-tools">
              <label className="search-box">
                <Icon name="search" size={15} />
                <input
                  type="search"
                  placeholder="Search workflow, repo, branch, run ID, diagnosis..."
                  value={searchQuery}
                  onChange={(event) => setSearchQuery(event.target.value)}
                  aria-label="Search investigations"
                />
              </label>

              <label className="status-filter">
                <span className="sr-only">Filter by status</span>
                <select
                  value={statusFilter}
                  onChange={(event) => setStatusFilter(event.target.value)}
                  aria-label="Filter investigations by status"
                >
                  {STATUS_FILTER_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                    </option>
                  ))}
                </select>
              </label>
            </div>
          </div>

          {investigationError ? (
            <div className="state-box">
              <span className="state-symbol">
                <Icon name="alert" size={22} />
              </span>
              <strong>Could not load investigations</strong>
              <p>{investigationError}</p>
              <button
                type="button"
                className="button button-secondary"
                onClick={() => void loadInvestigations()}
              >
                Try again
              </button>
            </div>
          ) : investigationsLoading && investigations.length === 0 ? (
            <div className="state-box">
              <LoaderCircle className="spinner" size={22} />
              <strong>Loading investigations</strong>
              <p>Retrieving recent workflow analysis from the backend.</p>
            </div>
          ) : investigations.length === 0 ? (
            <div className="state-box">
              <span className="state-symbol">
                <Icon name="activity" size={22} />
              </span>
              <strong>No investigations yet</strong>
              <p>
                When a GitHub Actions workflow failure reaches your webhook,
                its investigation will appear here.
              </p>
            </div>
          ) : (
            <div className="investigation-layout">
              <InvestigationList
                investigations={investigations}
                selectedInvestigationId={selectedInvestigationId}
                setSelectedInvestigationId={setSelectedInvestigationId}
                searchQuery={searchQuery}
                statusFilter={statusFilter}
              />

              <InvestigationReport item={selectedInvestigation} />
            </div>
          )}

          <div className="panel-footer">
            <span>
              <span className="status-dot online" />
              Auto-refresh every 15 seconds
            </span>
            <span>
              {investigationCount} record
              {investigationCount === 1 ? "" : "s"} · investigation history
            </span>
          </div>
        </section>

        <section className="roadmap-panel" id="safety">
          <div className="roadmap-icon">
            <Icon name="shield" size={21} />
          </div>

          <div className="roadmap-copy">
            <div className="panel-kicker">SAFETY MODEL</div>
            <h2>Evidence first. Human approval always.</h2>
            <p>
              FixPilot retrieves workflow logs and relevant source files, analyzes failures, and can propose and verify repairs in isolation. Publishing is gated: a repair must be Docker-verified and explicitly human-approved before the backend pushes a new repair branch and creates a pull request through the GitHub integration. FixPilot never pushes to the base branch and never auto-merges.
            </p>
          </div>

          <div className="roadmap-progress">
            <div className="progress-label">
              <span>FIXPILOT DASHBOARD</span>
              <strong>{backendStatus === "online" ? "CONNECTED" : "CHECKING"}</strong>
            </div>
            <div className="progress-track">
              <span />
            </div>
            <small>
              Repository and investigation API{" "}
              {lastRefreshed
                ? `· refreshed ${new Date(lastRefreshed).toLocaleTimeString()}`
                : "· awaiting first refresh"}
            </small>
          </div>
        </section>

        <footer className="page-footer">
          <span>
            FIXPILOT <span className="footer-dot">•</span> LOCAL DEVELOPMENT
          </span>
          <span>Human approval before consequential changes.</span>
        </footer>
      </main>
    </div>
  );
}

export default App;
