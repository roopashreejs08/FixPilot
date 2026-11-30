import test from "node:test";
import assert from "node:assert/strict";

import {
  getAffectedFileDetails,
  getClassification,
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
  matchesInvestigationQuery,
  normalizeStatus,
} from "./investigationMapping.js";

const persistedRecord = {
  run_id: 1001,
  status: "completed",
  conclusion: "failure",
  workflow_name: "CI",
  diagnosis: {
    classification: undefined,
    failure_category: "test_failure",
    confidence: "high",
    summary: "A unit test failed.",
    suggested_fix: "Update src/widget.py to return the product.",
    affected_files: ["src/widget.py"],
  },
};

test("normalizes an already-normalized status string", () => {
  assert.equal(normalizeStatus("completed"), "completed");
  assert.equal(normalizeStatus("failed"), "failed");
  assert.equal(normalizeStatus("investigating"), "investigating");
  assert.equal(normalizeStatus(""), "unknown");
  assert.equal(normalizeStatus(undefined), "unknown");
});

test("normalizes status objects instead of falling through to unknown", () => {
  assert.equal(normalizeStatus({ status: "completed" }), "completed");
  assert.equal(normalizeStatus({ conclusion: "failure" }), "failed");
  assert.equal(normalizeStatus({ state: "in_progress" }), "investigating");
  assert.equal(getStatus(persistedRecord), "completed");
});

test("labels normalized statuses without leaking underscores", () => {
  assert.equal(getStatusLabel("completed"), "completed");
  assert.equal(getStatusLabel("in_progress"), "in progress");
  assert.equal(getStatusLabel(""), "unknown");
});

test("reads diagnosis and classification from persisted records", () => {
  assert.equal(getDiagnosis(persistedRecord).failure_category, "test_failure");
  assert.equal(getClassification(persistedRecord), "test_failure");
  assert.equal(getClassificationLabel(persistedRecord), "test failure");
  assert.equal(getClassification({}), "Not provided");
});

test("formats confidence values", () => {
  assert.equal(getConfidence(persistedRecord), "high");
  assert.equal(getConfidence({ diagnosis: { confidence: 0.82 } }), "82%");
  assert.equal(getConfidence({}), "Not provided");
});

test("maps diagnosis.affected_files into renderable file details", () => {
  const details = getAffectedFileDetails(persistedRecord);

  assert.deepEqual(details, [{ path: "src/widget.py" }]);
});

test("supports the historical source_evidence shape", () => {
  const historical = {
    run_id: 1002,
    diagnosis: {
      source_evidence: {
        affected_file_details: [
          { path: "pkg/legacy.js", reason: "Stack trace points here" },
        ],
      },
    },
  };

  assert.deepEqual(getAffectedFileDetails(historical), [
    { path: "pkg/legacy.js", reason: "Stack trace points here" },
  ]);
});

test("merges and deduplicates affected files from multiple shapes", () => {
  const record = {
    diagnosis: {
      affected_files: ["src/app.ts", "src/util.ts"],
      source_evidence: {
        affected_file_details: [
          { path: "src/app.ts", reason: "Primary failure" },
          { path: "src/extra.ts", reason: "Related" },
        ],
      },
    },
  };

  assert.deepEqual(getAffectedFileDetails(record), [
    { path: "src/app.ts", reason: "Primary failure" },
    { path: "src/extra.ts", reason: "Related" },
    { path: "src/util.ts" },
  ]);
});

test("returns an empty list when no affected-file evidence exists", () => {
  assert.deepEqual(getAffectedFileDetails({}), []);
  assert.deepEqual(getAffectedFileDetails({ diagnosis: {} }), []);
  assert.deepEqual(getAffectedFileDetails(null), []);
});

test("keeps records independent so multiple runs do not bleed", () => {
  const other = {
    run_id: 1003,
    status: "failed",
    diagnosis: { affected_files: ["lib/other.go"] },
  };

  assert.deepEqual(getAffectedFileDetails(persistedRecord), [
    { path: "src/widget.py" },
  ]);
  assert.deepEqual(getAffectedFileDetails(other), [{ path: "lib/other.go" }]);
  assert.equal(getStatus(other), "failed");
});

test("surfaces unverified paths and prose warnings without rewriting prose", () => {
  const record = {
    diagnosis: {
      suggested_fix: "Update src/widgte.py to multiply the values.",
      affected_files: ["src/widget.py"],
      unverified_affected_files: ["src/missing.py"],
      prose_unverified_paths: ["src/widgte.py"],
      path_warnings: [
        "Structured affected_files path not found: src/missing.py",
      ],
    },
  };

  assert.equal(
    getDiagnosis(record).suggested_fix,
    "Update src/widgte.py to multiply the values."
  );
  assert.deepEqual(getUnverifiedAffectedFiles(record), ["src/missing.py"]);
  assert.deepEqual(getSuggestedFixPathWarnings(record), ["src/widgte.py"]);
  assert.deepEqual(getPathWarnings(record), [
    "Structured affected_files path not found: src/missing.py",
  ]);
  assert.deepEqual(getSourceEvidence(record), {});
});

test("normalizes every investigation status the backend can persist", () => {
  assert.equal(normalizeStatus("incomplete"), "incomplete");
  assert.equal(normalizeStatus("retrying"), "retrying");
  assert.equal(normalizeStatus("recovery_required"), "recovery_required");
  assert.equal(normalizeStatus("recovery required"), "recovery_required");
  assert.equal(normalizeStatus("verification_unsupported"), "verification_unsupported");
  assert.equal(normalizeStatus("unsupported"), "verification_unsupported");
  assert.equal(normalizeStatus("cancelled"), "cancelled");
  assert.equal(normalizeStatus("timed_out"), "timed_out");
  assert.equal(getStatusLabel("recovery_required"), "recovery required");
  assert.equal(
    getStatusLabel("verification_unsupported"),
    "verification unsupported"
  );
});

test("extracts generic workflow metadata including branch, attempt and path", () => {
  const record = {
    repository: "octo/example",
    workflow_name: "Build and test",
    workflow_id: 987654,
    workflow_path: ".github/workflows/any-name.yml",
    run_id: 555001,
    run_attempt: 3,
    event_trigger: "pull_request",
    branch: "feature/arbitrary-branch",
    commit_sha: "b".repeat(40),
    error: "Logs unavailable",
    recovery_reason: "stale_investigating_recovered_on_startup",
    diagnosis: { failure_category: "build" },
  };

  const metadata = getWorkflowMetadata(record);

  assert.equal(metadata.repository, "octo/example");
  assert.equal(metadata.workflowName, "Build and test");
  assert.equal(metadata.workflowId, 987654);
  assert.equal(metadata.workflowPath, ".github/workflows/any-name.yml");
  assert.equal(metadata.runId, 555001);
  assert.equal(metadata.runAttempt, 3);
  assert.equal(metadata.event, "pull_request");
  assert.equal(metadata.branch, "feature/arbitrary-branch");
  assert.equal(metadata.commit, "b".repeat(40));
  assert.equal(getInvestigationError(record), "Logs unavailable");
  assert.equal(
    getRecoveryReason(record),
    "stale_investigating_recovered_on_startup"
  );
});

test("searches by workflow, repository, branch, run id, attempt and diagnosis", () => {
  const record = {
    repository: "octo/example",
    workflow_name: "Build and test",
    workflow_path: ".github/workflows/matrix.yml",
    run_id: 555001,
    run_attempt: 2,
    branch: "release/2026",
    event_trigger: "push",
    commit_sha: "c".repeat(40),
    diagnosis: {
      summary: "Gradle dependency resolution failed",
      root_cause: "A version constraint is missing.",
      failure_category: "dependency",
      affected_files: ["services/api/build.gradle"],
    },
  };

  for (const query of [
    "octo/example",
    "build and test",
    "release/2026",
    "555001",
    "attempt 2",
    "matrix.yml",
    "dependency",
    "version constraint",
    "build.gradle",
    "push",
  ]) {
    assert.equal(
      matchesInvestigationQuery(record, query),
      true,
      `expected query to match: ${query}`
    );
  }

  assert.equal(matchesInvestigationQuery(record, "python pytest"), false);
});

test("filters by status without hiding verification-unsupported records", () => {
  const records = [
    { run_id: 1, status: "completed", workflow_name: "A" },
    { run_id: 2, status: "failed", workflow_name: "B" },
    { run_id: 3, status: "incomplete", workflow_name: "C" },
    { run_id: 4, status: "retrying", workflow_name: "D" },
    { run_id: 5, status: "recovery_required", workflow_name: "E" },
    {
      run_id: 6,
      status: "completed",
      workflow_name: "F",
      verification_unsupported: true,
    },
  ];

  assert.deepEqual(
    filterInvestigations(records, { status: "failed" }).map((r) => r.run_id),
    [2]
  );
  assert.deepEqual(
    filterInvestigations(records, { status: "incomplete" }).map((r) => r.run_id),
    [3]
  );
  assert.deepEqual(
    filterInvestigations(records, { status: "verification_unsupported" }).map(
      (r) => r.run_id
    ),
    [6]
  );
  assert.deepEqual(
    filterInvestigations(records, { query: "incomplete" }).map((r) => r.run_id),
    [3]
  );
});

test("surfaces verification unsupported instead of treating it as verified", () => {
  const repair = {
    status: "verification_failed",
    verification_unsupported: true,
    last_verification_status: "unsupported",
    last_verification: {
      verified: false,
      status: "unsupported",
      reason: "No supported build/test ecosystem was detected.",
      command: { command_id: null, display: "", runner: null },
      comparison: { reasons: ["verification_unsupported", "test_command_not_run"] },
    },
  };

  const state = getVerificationState(repair);

  assert.equal(state.unsupported, true);
  assert.equal(state.status, "verification_unsupported");
  assert.match(state.reason, /No supported build\/test ecosystem/);
  assert.equal(state.command, "");
});
