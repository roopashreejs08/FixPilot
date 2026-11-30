/**
 * Pure mapping helpers for investigation records returned by the backend.
 *
 * These helpers accept either a full investigation record or an already
 * normalized value. Keeping them free of React imports makes the mapping
 * directly testable with Node's built-in test runner.
 */

const COMPLETED_STATUSES = ["success", "successful", "completed", "complete"];
const FAILED_STATUSES = ["failure", "failed", "error"];
const INVESTIGATING_STATUSES = [
  "queued",
  "in_progress",
  "in-progress",
  "investigating",
  "pending",
  "running",
];
const INCOMPLETE_STATUSES = ["incomplete", "partial", "interrupted"];
const RETRYING_STATUSES = ["retrying", "retry", "recovering", "reconciling"];
const RECOVERY_REQUIRED_STATUSES = [
  "recovery_required",
  "recovery-required",
  "recovery required",
  "needs_recovery",
  "requires_recovery",
];
const VERIFICATION_UNSUPPORTED_STATUSES = [
  "verification_unsupported",
  "verification-unsupported",
  "verification not supported",
  "unsupported",
];
const CANCELLED_STATUSES = ["cancelled", "canceled"];
const TIMED_OUT_STATUSES = ["timed_out", "timedout", "timed out", "timeout"];

export const STATUS_FILTER_OPTIONS = [
  { value: "all", label: "All statuses" },
  { value: "investigating", label: "Investigating" },
  { value: "completed", label: "Completed" },
  { value: "failed", label: "Failed" },
  { value: "incomplete", label: "Incomplete" },
  { value: "retrying", label: "Retrying" },
  { value: "recovery_required", label: "Recovery required" },
  { value: "verification_unsupported", label: "Verification unsupported" },
  { value: "cancelled", label: "Cancelled" },
  { value: "timed_out", label: "Timed out" },
];

export function getDiagnosis(item) {
  return item?.diagnosis || item?.analysis || item?.result || {};
}

/**
 * Normalize a status that may be a string (already normalized) or an object
 * such as `{status, conclusion, state}`. Passing an object into the old
 * string-only mapper produced `"unknown"`, which is the dashboard bug.
 */
export function normalizeStatus(value) {
  if (value && typeof value === "object") {
    return normalizeStatus(
      value.status ?? value.conclusion ?? value.state ?? undefined
    );
  }

  const raw = String(value ?? "unknown").trim().toLowerCase();

  if (!raw) return "unknown";
  if (COMPLETED_STATUSES.includes(raw)) return "completed";
  if (FAILED_STATUSES.includes(raw)) return "failed";
  if (INVESTIGATING_STATUSES.includes(raw)) return "investigating";
  if (INCOMPLETE_STATUSES.includes(raw)) return "incomplete";
  if (RETRYING_STATUSES.includes(raw)) return "retrying";
  if (RECOVERY_REQUIRED_STATUSES.includes(raw)) return "recovery_required";
  if (VERIFICATION_UNSUPPORTED_STATUSES.includes(raw)) {
    return "verification_unsupported";
  }
  if (CANCELLED_STATUSES.includes(raw)) return "cancelled";
  if (TIMED_OUT_STATUSES.includes(raw)) return "timed_out";

  return raw.replaceAll(" ", "_");
}

export function getStatus(item) {
  return normalizeStatus(item);
}

export function getStatusLabel(status) {
  return String(status || "unknown").replaceAll("_", " ");
}

export function getClassification(item) {
  const diagnosis = getDiagnosis(item);

  return (
    diagnosis?.classification ||
    diagnosis?.failure_category ||
    item?.classification ||
    item?.failure_category ||
    diagnosis?.failure_type ||
    "Not provided"
  );
}

export function getClassificationLabel(item) {
  return String(getClassification(item)).replaceAll("_", " ");
}

export function getConfidence(item) {
  const diagnosis = getDiagnosis(item);
  const confidence = diagnosis?.confidence ?? item?.confidence;

  if (confidence === undefined || confidence === null || confidence === "") {
    return "Not provided";
  }

  if (typeof confidence === "number") {
    return confidence <= 1
      ? `${Math.round(confidence * 100)}%`
      : `${Math.round(confidence)}%`;
  }

  return String(confidence);
}

export function getSourceEvidence(item) {
  const diagnosis = getDiagnosis(item);

  return diagnosis?.source_evidence || item?.source_evidence || {};
}

function normalizeFileEntry(entry) {
  if (typeof entry === "string") {
    const path = entry.trim();
    return path ? [{ path }] : [];
  }

  if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
    return [];
  }

  const path = entry.path || entry.file || entry.filename || entry.name;

  if (!path || typeof path !== "string" || !path.trim()) {
    return [];
  }

  const detail = { path: path.trim() };
  const reason = entry.reason || entry.note || entry.why;

  if (typeof reason === "string" && reason.trim()) {
    detail.reason = reason.trim();
  }

  return [detail];
}

function normalizeFileGroup(group) {
  if (!group) return [];

  if (Array.isArray(group)) {
    return group.flatMap(normalizeFileEntry);
  }

  if (typeof group === "object") {
    return Object.entries(group).flatMap(([path, value]) => {
      if (typeof value === "string") {
        return normalizeFileEntry({ path, reason: value });
      }

      if (value && typeof value === "object") {
        return normalizeFileEntry({ path, ...value });
      }

      return normalizeFileEntry({ path });
    });
  }

  return [];
}

/**
 * Return a deduplicated list of `{path, reason?}` objects.
 *
 * The backend persists `diagnosis.affected_files` (an array of paths) while
 * older records may use `diagnosis.source_evidence.affected_file_details`.
 * Both shapes are supported so historical investigations keep rendering.
 */
export function getAffectedFileDetails(source) {
  const diagnosis = getDiagnosis(source);
  const evidence = getSourceEvidence(source);

  const groups = [
    diagnosis?.affected_file_details,
    evidence?.affected_file_details,
    evidence?.files,
    diagnosis?.affected_files,
    evidence?.affected_files,
    source?.affected_file_details,
    source?.affected_files,
  ];

  const details = [];
  const seen = new Set();

  for (const group of groups) {
    for (const detail of normalizeFileGroup(group)) {
      if (seen.has(detail.path)) continue;
      seen.add(detail.path);
      details.push(detail);
    }
  }

  return details;
}

export function getUnverifiedAffectedFiles(item) {
  const diagnosis = getDiagnosis(item);
  const values = diagnosis?.unverified_affected_files;

  if (!Array.isArray(values)) return [];

  return values.filter(
    (value) => typeof value === "string" && value.trim()
  );
}

export function getPathWarnings(item) {
  const diagnosis = getDiagnosis(item);
  const warnings = diagnosis?.path_warnings;

  if (!Array.isArray(warnings)) return [];

  return warnings.filter(
    (warning) => typeof warning === "string" && warning.trim()
  );
}

export function getSuggestedFixPathWarnings(item) {
  const diagnosis = getDiagnosis(item);
  const paths = diagnosis?.prose_unverified_paths;

  if (!Array.isArray(paths)) return [];

  return paths.filter((path) => typeof path === "string" && path.trim());
}

function firstValue(...values) {
  for (const value of values) {
    if (value === undefined || value === null || value === "") continue;
    if (typeof value === "string" && !value.trim()) continue;
    return value;
  }
  return "";
}

/**
 * Normalize every workflow/run field the backend persists so the dashboard can
 * show generic metadata for any repository, workflow or branch.
 */
export function getWorkflowMetadata(item) {
  const run = item?.run_details || {};

  return {
    repository: firstValue(
      item?.repository,
      item?.repository_full_name,
      item?.repository_name,
      run?.repository,
      "Unknown repository"
    ),
    workflowName: firstValue(
      item?.workflow_name,
      run?.name,
      item?.name,
      "GitHub Actions workflow"
    ),
    workflowId: firstValue(item?.workflow_id, run?.workflow_id),
    workflowPath: firstValue(
      item?.workflow_path,
      run?.workflow_path,
      item?.path
    ),
    runId: firstValue(item?.run_id, item?.workflow_run_id, run?.id),
    runAttempt: firstValue(item?.run_attempt, run?.run_attempt, 1),
    event: firstValue(
      item?.event_trigger,
      item?.event,
      run?.event,
      run?.event_trigger
    ),
    branch: firstValue(
      item?.branch,
      item?.head_branch,
      run?.branch,
      run?.head_branch
    ),
    commit: firstValue(
      item?.commit_sha,
      item?.head_sha,
      run?.commit_sha,
      run?.head_sha
    ),
    runUrl: firstValue(item?.run_url, run?.html_url, item?.workflow_url),
    error: getInvestigationError(item),
    recoveryReason: getRecoveryReason(item),
  };
}

export function getInvestigationError(item) {
  const diagnosis = getDiagnosis(item);
  const candidate = firstValue(
    item?.error,
    item?.investigation_error,
    item?.failure_message,
    item?.run_details?.error,
    typeof diagnosis?.error === "string" ? diagnosis.error : ""
  );

  return typeof candidate === "string" ? candidate.trim() : "";
}

export function getRecoveryReason(item) {
  const candidate = firstValue(
    item?.recovery_reason,
    item?.recovery?.reason,
    item?.run_details?.recovery_reason
  );

  return typeof candidate === "string" ? candidate.trim() : "";
}

/**
 * Describe the verification state attached to an investigation or repair.
 * A completed investigation can still be "verification unsupported" when the
 * project had no supported test runner; that must be visible, not hidden.
 */
export function getVerificationState(item) {
  const repair = item?.latest_repair || item?.repair || item || {};
  const verification =
    item?.last_verification || repair?.last_verification || {};
  const rawStatus = firstValue(
    verification?.status,
    repair?.last_verification_status,
    item?.verification_status,
    item?.last_verification_status
  );
  const status = normalizeStatus(rawStatus);
  const unsupported =
    status === "verification_unsupported" ||
    verification?.status === "unsupported" ||
    repair?.verification_unsupported === true ||
    repair?.last_verification_status === "unsupported" ||
    item?.verification_unsupported === true;

  const reasons = Array.isArray(verification?.comparison?.reasons)
    ? verification.comparison.reasons.filter(Boolean)
    : [];

  return {
    status: unsupported ? "verification_unsupported" : status,
    unsupported,
    reason:
      firstValue(verification?.reason, verification?.error, reasons.join("; ")) ||
      "",
    command:
      verification?.command?.display ||
      verification?.command?.command_id ||
      "",
    image:
      verification?.baseline?.image ||
      verification?.repaired?.image ||
      verification?.preparation?.image ||
      "",
  };
}

function searchableValues(item) {
  const metadata = getWorkflowMetadata(item);
  const diagnosis = getDiagnosis(item);
  const status = normalizeStatus(item);
  const verification = getVerificationState(item);
  const affected = getAffectedFileDetails(item).map((file) => file.path);

  return [
    metadata.repository,
    metadata.workflowName,
    metadata.workflowId,
    metadata.workflowPath,
    metadata.runId,
    metadata.runAttempt,
    metadata.runId ? `run ${metadata.runId}` : "",
    metadata.runAttempt ? `attempt ${metadata.runAttempt}` : "",
    metadata.event,
    metadata.branch,
    metadata.commit,
    metadata.error,
    metadata.recoveryReason,
    status,
    getStatusLabel(status),
    verification.status,
    verification.reason,
    diagnosis?.summary,
    diagnosis?.root_cause,
    diagnosis?.likely_root_cause,
    diagnosis?.failure_category,
    diagnosis?.classification,
    diagnosis?.suggested_fix,
    item?.source_retrieval_error,
    ...affected,
  ];
}

export function matchesInvestigationQuery(item, query) {
  const needle = String(query ?? "").trim().toLowerCase();
  if (!needle) return true;

  const haystack = searchableValues(item)
    .filter((value) => value !== undefined && value !== null)
    .map((value) => String(value))
    .filter((value) => value.trim())
    .join(" ")
    .toLowerCase();

  return haystack.includes(needle);
}

/**
 * Filter investigations by canonical status and a free-text query that covers
 * workflow, repository, branch, run ID/attempt, commit, event and diagnosis.
 */
export function filterInvestigations(
  investigations,
  { query = "", status = "all" } = {}
) {
  const normalizedFilter =
    status && status !== "all" ? normalizeStatus(status) : "all";

  return (Array.isArray(investigations) ? investigations : []).filter(
    (item) => {
      if (normalizedFilter !== "all") {
        const itemStatus = normalizeStatus(item);
        const verification = getVerificationState(item);
        if (
          itemStatus !== normalizedFilter &&
          verification.status !== normalizedFilter
        ) {
          return false;
        }
      }

      return matchesInvestigationQuery(item, query);
    }
  );
}
