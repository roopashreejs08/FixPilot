
import ast
import asyncio
import os
import posixpath
import re
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

ENV_FILE = Path(__file__).resolve().parent / ".env"
load_dotenv(dotenv_path=ENV_FILE, override=True)

from ai_analyzer import analyze_failure
from ecosystem import build_project_context, detect_ecosystems, manifest_paths, summarize_for_record
from github_auth import (
    get_installation_access_token,
    get_installation_token_diagnostics,
    get_repository_file_contents,
    get_repository_tree,
    get_workflow_run,
    get_workflow_run_jobs,
    get_workflow_run_logs,
)
from github_discovery import discover_repositories
from webhook_handler import (
    WebhookError,
    claim_delivery,
    complete_delivery,
    fail_delivery,
    parse_workflow_run_event,
    verify_signature,
)
from repair_manager import (
    approve_repair,
    cancel_repair,
    get_repair,
    list_repairs,
    propose_repair,
    reject_repair,
)
from verification_manager import verify_repair
from publish_manager import publish_repair, get_repair_pr_status
from investigation_store import (
    claim_investigation,
    find_investigation_by_run_id,
    get_investigation,
    get_investigation_history,
    init_store,
    record_investigation,
    recover_stale_investigations,
    recover_stale_webhook_deliveries,
    upsert_investigation,
)
from failure_memory import build_gemini_historical_context, find_similar_investigations, investigation_ref, resolve_investigation
from logging_utils import configure_logging, get_logger, log_event, safe_error_payload
from reconciliation import (
    sync_enabled,
    sync_interval_seconds,
    sync_on_startup,
    sync_recent_failed_runs,
    sync_startup_delay_seconds,
)

configure_logging()
_log = get_logger("main")

app = FastAPI(
    title="FixPilot API",
    version="0.3.0",
    description="AI-powered CI/CD failure investigation agent",
)


@app.on_event("startup")
def _startup() -> None:
    init_store()
    try:
        recovered = recover_stale_webhook_deliveries()
        if recovered:
            log_event(
                _log,
                30,
                "stale_webhook_deliveries_recovered",
                "Recovered stale webhook deliveries left in processing",
                component="main",
                operation="startup",
                status="recovered",
                data={"recovered": recovered},
            )
    except Exception as exc:
        log_event(
            _log,
            40,
            "stale_webhook_delivery_recovery_failed",
            "Could not recover stale webhook deliveries",
            component="main",
            operation="startup",
            status="failed",
            data=safe_error_payload(exc, category="webhook_delivery"),
        )
    try:
        stale_seconds = int(os.getenv("FIXPILOT_INVESTIGATION_STALE_SECONDS", "900") or "900")
        recovered_investigations = recover_stale_investigations(stale_seconds)
        if recovered_investigations:
            log_event(
                _log,
                30,
                "stale_investigations_recovered",
                "Recovered investigations interrupted by a restart",
                component="main",
                operation="startup",
                status="recovered",
                data={"recovered": recovered_investigations},
            )
    except Exception as exc:
        log_event(
            _log,
            40,
            "stale_investigation_recovery_failed",
            "Could not recover stale investigations",
            component="main",
            operation="startup",
            status="failed",
            data=safe_error_payload(exc, category="investigation"),
        )
    if sync_enabled() and sync_on_startup():
        _ensure_sync_thread()


_sync_thread_lock = threading.Lock()
_sync_thread: threading.Thread | None = None


def _run_sync_once_blocking() -> None:
    try:
        summary = asyncio.run(sync_recent_failed_runs())
        log_event(
            _log,
            20,
            "reconciliation_completed",
            "Automatic GitHub reconciliation completed",
            component="main",
            operation="reconciliation",
            status="completed",
            data={
                "repositories": summary.get("repositories"),
                "failed_runs": summary.get("failed_runs"),
                "investigated": summary.get("investigated"),
                "skipped": summary.get("skipped"),
                "errors": len(summary.get("errors") or []),
            },
        )
    except Exception as exc:
        log_event(
            _log,
            40,
            "reconciliation_failed",
            "Automatic GitHub reconciliation failed",
            component="main",
            operation="reconciliation",
            status="failed",
            data=safe_error_payload(exc, category="reconciliation"),
        )


def _sync_loop() -> None:
    try:
        delay = sync_startup_delay_seconds()
        if delay:
            time.sleep(delay)
        while sync_enabled():
            _run_sync_once_blocking()
            time.sleep(sync_interval_seconds())
    except Exception:
        # A daemon loop must never take the API process down.
        pass


def _ensure_sync_thread() -> None:
    global _sync_thread
    with _sync_thread_lock:
        if _sync_thread is not None and _sync_thread.is_alive():
            return
        _sync_thread = threading.Thread(
            target=_sync_loop,
            name="fixpilot-reconciliation",
            daemon=True,
        )
        _sync_thread.start()

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:5174",
        "http://127.0.0.1:5174",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

MAX_WEBHOOK_PAYLOAD_BYTES = 1_000_000
MAX_SOURCE_FILES = 5
MAX_SOURCE_FILE_BYTES = 20_000
MAX_SOURCE_CODE_CHARS = 10_000


ALLOWED_SOURCE_EXTENSIONS = {
    ".py", ".pyi",
    ".js", ".jsx", ".mjs", ".cjs",
    ".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte",
    ".java", ".kt", ".kts",
    ".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx",
    ".cs", ".fs", ".fsx", ".vb", ".go", ".rs",
    ".php", ".inc", ".rb", ".rake",
    ".swift", ".scala", ".sc", ".dart", ".ex", ".exs",
    ".html", ".css", ".scss", ".less",
    ".json", ".toml", ".ini", ".cfg", ".properties",
    ".yml", ".yaml", ".xml", ".gradle", ".sbt", ".cmake",
    ".sql", ".sh", ".ps1", ".md", ".txt",
}


IGNORED_LOG_FILENAMES = {"job.txt", "log.txt", "system.txt"}

# Extensions used for source discovery. These do not expand the set of files
# that GitHub retrieval is allowed to return.
LANGUAGE_EXTENSIONS = {
    "python": (".py", ".pyi"),
    "javascript": (".js", ".jsx", ".mjs", ".cjs"),
    "typescript": (".ts", ".tsx", ".mts", ".cts"),
    "java": (".java",),
    "kotlin": (".kt", ".kts"),
    "c": (".c", ".h"),
    "cpp": (".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx", ".h"),
    "csharp": (".cs",),
    "fsharp": (".fs", ".fsx"),
    "go": (".go",),
    "rust": (".rs",),
    "php": (".php", ".inc"),
    "ruby": (".rb", ".rake"),
    "swift": (".swift",),
    "scala": (".scala", ".sc"),
    "dart": (".dart",),
    "elixir": (".ex", ".exs"),
}

class FailureRequest(BaseModel):
    logs: str = Field(min_length=1, max_length=15000)
    source_code: str = Field(default="", max_length=10000)


def _is_safe_repository_path(path: str) -> bool:
    """Return whether a candidate is a safe repository-relative path."""
    if not isinstance(path, str):
        return False

    path = path.replace("\\", "/").strip()

    if (
        not path
        or "\x00" in path
        or path.startswith("/")
        or re.match(r"^[A-Za-z]:", path)
    ):
        return False

    parts = path.split("/")

    if any(part in {"", ".", ".."} for part in parts):
        return False

    if os.path.basename(path).lower() in IGNORED_LOG_FILENAMES:
        return False

    if posixpath.splitext(path)[1].lower() not in ALLOWED_SOURCE_EXTENSIONS:
        return False

    return True


def extract_candidate_paths(
    logs: str,
    owner: str | None = None,
    repository_name: str | None = None,
) -> list[str]:
    """Extract safe-looking repository-relative source paths from CI logs."""
    if not isinstance(logs, str) or not logs:
        return []

    extensions = "|".join(
        re.escape(ext.lstrip("."))
        for ext in sorted(ALLOWED_SOURCE_EXTENSIONS, key=len, reverse=True)
    )

    path_pattern = re.compile(
        rf"(?<![A-Za-z0-9_./-])"
        rf"((?:[A-Za-z0-9_.@+-]+/)*[A-Za-z0-9_.@+-]+\.(?:{extensions}))"
        rf"(?=$|[\s'\"`:;,)\]\}}@])",
        re.IGNORECASE,
    )

    repository_prefix = (
        f"{owner}/{repository_name}/"
        if owner and repository_name
        else None
    )

    candidates = []
    seen = set()

    for match in path_pattern.finditer(logs):
        path = match.group(1).replace("\\", "/").strip()

        if repository_prefix and path.startswith(repository_prefix):
            path = path[len(repository_prefix):]

        if path.startswith("./"):
            path = path[2:]

        if not _is_safe_repository_path(path):
            continue

        if path not in seen:
            seen.add(path)
            candidates.append(path)

        if len(candidates) >= MAX_SOURCE_FILES:
            break

    return candidates


def _looks_like_test_path(path: str) -> bool:
    normalized = path.replace("\\", "/")
    filename = normalized.rsplit("/", 1)[-1].lower()
    parts = [part.lower() for part in normalized.split("/")]
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename

    if any(part in {"tests", "test", "__tests__", "spec", "specs", "testdata", "test-data"} for part in parts[:-1]):
        return True

    patterns = (
        filename.startswith(("test_", "test-", "tests_")),
        filename.startswith("test."),
        filename.endswith(("_test.py", "_test.go", "_test.rb", "_spec.rb", "_tests.rs", "_test.dart", "_test.ts", "_test.js")),
        ".test." in filename,
        ".spec." in filename,
        stem.endswith(("test", "tests", "spec", "specs")),
        filename.endswith(("test.java", "tests.java", "test.kt", "tests.kt", "test.cs", "tests.cs", "test.swift", "tests.swift", "test.scala", "tests.scala")),
    )
    return any(patterns)


def extract_test_paths(logs: str) -> list[str]:
    """Find test paths without truncating the log scan to five candidates."""
    if not isinstance(logs, str) or not logs:
        return []

    extensions = "|".join(
        re.escape(ext.lstrip("."))
        for ext in sorted(ALLOWED_SOURCE_EXTENSIONS, key=len, reverse=True)
    )

    path_pattern = re.compile(
        rf"(?<![A-Za-z0-9_./-])"
        rf"((?:[A-Za-z0-9_.@+-]+/)*[A-Za-z0-9_.@+-]+\.(?:{extensions}))"
        rf"(?=$|[\s'\"`:;,)\]\}}@])",
        re.IGNORECASE,
    )

    test_paths = []
    seen = set()

    for match in path_pattern.finditer(logs):
        path = match.group(1).replace("\\", "/").strip()

        if path.startswith("./"):
            path = path[2:]

        if not _is_safe_repository_path(path):
            continue

        if _looks_like_test_path(path) and path not in seen:
            seen.add(path)
            test_paths.append(path)

    return test_paths[:MAX_SOURCE_FILES]


def _module_to_candidate_paths(
    module: str,
    test_directory: str,
    extensions: tuple[str, ...],
) -> list[str]:
    """Generate safe root-relative and test-relative candidates for a module."""
    if not isinstance(module, str):
        return []

    module = module.strip().strip("\"'").replace("\\", "/")

    if not module or "\x00" in module:
        return []

    # External package names and URLs are not necessarily repository files.
    if module.startswith(("http://", "https://", "node:", "@types/")):
        return []

    

    candidates = []

    if module.startswith("."):
        # Try the importing file's directory and repository root.
        relative_base = posixpath.normpath(
            posixpath.join(test_directory, module)
        )
        root_base = posixpath.normpath(module)

        bases = []

        for base in (relative_base, root_base):
            if (
                base
                and base not in {".", ".."}
                and not base.startswith("../")
                and not base.startswith("/")
                and not re.match(r"^[A-Za-z]:", base)
                and base not in bases
            ):
                bases.append(base)

        if not bases:
            return []
    else:
        # Python dotted names and Java package names map to paths.
        base = module.replace(".", "/") if "/" not in module else module
        bases = [base]

        if test_directory:
            relative = posixpath.normpath(
                posixpath.join(test_directory, base)
            )
            if relative != ".." and not relative.startswith("../"):
                bases.append(relative)

    for base in bases:
        base = posixpath.normpath(base)

        if (
            not base
            or base == "."
            or base == ".."
            or base.startswith("../")
            or base.startswith("/")
            or re.match(r"^[A-Za-z]:", base)
        ):
            continue

        existing_extension = posixpath.splitext(base)[1].lower()

        if existing_extension:
            proposed = [base]
        else:
            proposed = []

            for extension in extensions:
                proposed.extend(
                    [
                        base + extension,
                        posixpath.join(base, "index" + extension),
                        posixpath.join(base, "__init__" + extension),
                        posixpath.join(base, "mod" + extension),
                    ]
                )

        for candidate in proposed:
            candidate = candidate.replace("\\", "/")

            if _is_safe_repository_path(candidate):
                candidates.append(candidate)

    return candidates


def discover_implementation_paths(
    test_files: list[dict],
) -> list[str]:
    """
    Discover implementation-file candidates from retrieved test files.

    Supports common imports and local module references across Python,
    JavaScript/TypeScript, Java, C/C++, Go, Rust, PHP and Ruby.

    Results are candidates only. The GitHub API must confirm existence.
    """
    discovered = []
    seen = set()

    def add(path: str) -> None:
        if not _is_safe_repository_path(path):
            return

        if _looks_like_test_path(path):
            return

        if path not in seen:
            seen.add(path)
            discovered.append(path)

    def add_module(
        module: str,
        test_directory: str,
        extensions: tuple[str, ...],
    ) -> None:
        for candidate in _module_to_candidate_paths(
            module,
            test_directory,
            extensions,
        ):
            add(candidate)

    for test_file in test_files or []:
        if not isinstance(test_file, dict):
            continue

        test_path = test_file.get("path")
        content = test_file.get("content")

        if not isinstance(test_path, str) or not isinstance(content, str):
            continue

        test_path = test_path.replace("\\", "/")

        if not _is_safe_repository_path(test_path):
            continue

        test_directory = posixpath.dirname(test_path)
        lower_path = test_path.lower()
        filename = posixpath.basename(lower_path)

        # Python imports: import package.module and from package import item.
        if filename.endswith(".py"):
            try:
                tree = ast.parse(content)
            except (SyntaxError, ValueError, TypeError):
                tree = None

            if tree is not None:
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            add_module(
                                alias.name,
                                test_directory,
                                LANGUAGE_EXTENSIONS["python"],
                            )

                    elif isinstance(node, ast.ImportFrom):
                        if node.module:
                            add_module(
                                node.module,
                                test_directory,
                                LANGUAGE_EXTENSIONS["python"],
                            )

                        elif node.level:
                            parent = test_directory

                            for _ in range(max(0, node.level - 1)):
                                parent = posixpath.dirname(parent)

                            for alias in node.names:
                                add_module(
                                    posixpath.join(parent, alias.name),
                                    "",
                                    LANGUAGE_EXTENSIONS["python"],
                                )

        
        # JavaScript/TypeScript: imports, exports, require(), and import().
        if filename.endswith(
            (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts")
        ):
            js_patterns = (
                r"""(?:import|export)\s+(?:[\s\S]*?\s+from\s+)?["']([^"']+)["']""",
                r"""\brequire\s*\(\s*["']([^"']+)["']\s*\)""",
                r"""\bimport\s*\(\s*["']([^"']+)["']\s*\)""",
            )

            is_typescript = filename.endswith((".ts", ".tsx", ".mts", ".cts"))

            if is_typescript:
                preferred_extensions = (
                    LANGUAGE_EXTENSIONS["typescript"]
                    + LANGUAGE_EXTENSIONS["javascript"]
                )
            else:
                preferred_extensions = (
                    LANGUAGE_EXTENSIONS["javascript"]
                    + LANGUAGE_EXTENSIONS["typescript"]
                )

            for pattern in js_patterns:
                for match in re.finditer(pattern, content):
                    module = match.group(1)

                    # Resolve local imports only; ignore external packages.
                    if module.startswith("."):
                        add_module(
                            module,
                            test_directory,
                            preferred_extensions,
                        )


        # Java: import com.example.Type; wildcard package imports are skipped.
        if filename.endswith(".java"):
            pattern = (
                r"^\s*import\s+(?:static\s+)?"
                r"([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+)\s*;"
            )

            for match in re.finditer(pattern, content, re.MULTILINE):
                module = match.group(1)

                if not module.endswith(".*"):
                    candidate = module.replace(".", "/") + ".java"
                    add(candidate)

        
        # C/C++: discover local quoted headers and implementation files.
        if filename.endswith(
            (".c", ".h", ".cpp", ".hpp", ".cc", ".hh", ".cxx")
        ):
            for match in re.finditer(
                r'^\s*#\s*include\s*"([^"]+)"',
                content,
                re.MULTILINE,
            ):
                include_path = match.group(1).replace("\\", "/")

                if not include_path or include_path.startswith("/"):
                    continue

                # A quoted include is relative to the including file first.
                if test_directory:
                    add(
                        posixpath.normpath(
                            posixpath.join(test_directory, include_path)
                        )
                    )

                # Also try a repository-root path for common project layouts.
                add(include_path)


        # Go: local/internal package imports.
        if filename.endswith(".go"):
            import_pattern = (
                r'^\s*import\s+(?:"([^"]+)"|'
                r'[A-Za-z_]\w*\s+"([^"]+)")'
            )

            for match in re.finditer(
                import_pattern, content, re.MULTILINE
            ):
                module = match.group(1) or match.group(2)

                # Standard-library imports are not repository candidates.
                # Module paths with a slash may refer to repository packages.
                if "/" in module and not module.startswith(
                    ("http://", "https://")
                ):
                    add_module(module, "", LANGUAGE_EXTENSIONS["go"])

        # Rust: mod declarations and crate/self/super module references.
        if filename.endswith(".rs"):
            for match in re.finditer(
                r"^\s*mod\s+([A-Za-z_]\w*)\s*;",
                content,
                re.MULTILINE,
            ):
                module = match.group(1)
                add(module + ".rs")
                add(posixpath.join(module, "mod.rs"))

            for match in re.finditer(
                r"\buse\s+(?:crate|self|super)::"
                r"([A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)",
                content,
            ):
                module = match.group(1).replace("::", "/")
                add(module + ".rs")
                add(posixpath.join(module, "mod.rs"))

        
                # PHP: discover local require/include references.
        if filename.endswith((".php", ".inc")):
            php_pattern = re.compile(
                r"""\b(?:require|include)(?:_once)?\s*"""
                r"""(?:\(\s*)?["']([^"']+)["']""",
                re.IGNORECASE,
            )

            for match in php_pattern.finditer(content):
                module = match.group(1).strip().replace("\\", "/")

                # Only resolve explicit relative file references.
                if module.startswith("."):
                    add_module(
                        module,
                        test_directory,
                        LANGUAGE_EXTENSIONS["php"],
                    )


        # Ruby: require_relative points to local files.
        if filename.endswith(".rb"):
            for match in re.finditer(
                r"""require_relative\s+["']([^"']+)["']""",
                content,
            ):
                add_module(
                    match.group(1),
                    test_directory,
                    LANGUAGE_EXTENSIONS["ruby"],
                )

        # C#: using directives map loosely to namespace paths; only inferred
        # candidates are returned and GitHub must confirm existence.
        if filename.endswith(".cs"):
            for match in re.finditer(r"^\s*using\s+(?:static\s+)?([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)\s*;", content, re.MULTILINE):
                module = match.group(1)
                base = module.replace(".", "/")
                for ext in LANGUAGE_EXTENSIONS["csharp"]:
                    add(base + ext)
                    add(base + "/" + module.rsplit(".", 1)[-1] + ext)

        # Kotlin/Scala: package imports to source paths.
        if filename.endswith((".kt", ".kts", ".scala", ".sc")):
            lang = "kotlin" if filename.endswith((".kt", ".kts")) else "scala"
            for match in re.finditer(r"^\s*import\s+([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)", content, re.MULTILINE):
                module = match.group(1)
                base = module.replace(".", "/")
                for ext in LANGUAGE_EXTENSIONS[lang]:
                    add(base + ext)

        # Swift/Dart: relative file imports only.
        if filename.endswith((".swift", ".dart")):
            for match in re.finditer(r"""^\s*(?:import|part)\s+['"]([^'"]+)['"]""", content, re.MULTILINE):
                module = match.group(1).strip().replace("\\", "/")
                if module.startswith("."):
                    ext = ".swift" if filename.endswith(".swift") else ".dart"
                    add(posixpath.normpath(posixpath.join(test_directory, module)))
                    if not module.endswith(ext):
                        add(posixpath.normpath(posixpath.join(test_directory, module + ext)))

        # Elixir: relative imports/aliases.
        if filename.endswith((".ex", ".exs")):
            for match in re.finditer(r"""^\s*(?:import|alias|require)\s+([A-Z][\w.]*)""", content, re.MULTILINE):
                module = match.group(1).replace(".", "/")
                add("lib/" + module + ".ex")
                add("lib/" + module + ".exs")

        # Stop once we have enough candidates to respect the source budget.
        if len(discovered) >= MAX_SOURCE_FILES:
            break

    return discovered[:MAX_SOURCE_FILES]


def format_source_context(files: list[dict]) -> str:
    """Format retrieved files for the AI analyzer within a size limit."""
    sections = []
    total_chars = 0

    for item in files:
        path = item.get("path")
        content = item.get("content")

        if not isinstance(path, str) or not isinstance(content, str):
            continue

        section = f"FILE: {path}\n{content}\n"
        remaining = MAX_SOURCE_CODE_CHARS - total_chars

        if remaining <= 0:
            break

        section = section[:remaining]
        sections.append(section)
        total_chars += len(section)

    return "\n".join(sections)


async def investigate_failed_workflow(
    event: dict,
    delivery_id: str | None = None,
    source: str | None = None,
) -> None:
    """Investigate a failed GitHub Actions workflow.

    Called from the webhook path (with a delivery ID) and from GitHub-backed
    reconciliation (without one). Investigation records are keyed by
    repository + run_id, so both paths converge on exactly one record.
    """
    run_attempt = event.get("run_attempt") or 1
    initial_record = {
        "repository": event["full_name"],
        "repository_id": event["repository_id"],
        "run_id": event["run_id"],
        "run_attempt": run_attempt,
        "workflow_name": event.get("workflow_name"),
        "workflow_id": event.get("workflow_id"),
        "workflow_path": event.get("workflow_path"),
        "event_trigger": event.get("event"),
        "branch": event.get("branch"),
        "commit_sha": event.get("commit_sha"),
        "run_url": event.get("run_url"),
        "conclusion": event.get("conclusion"),
        "failure_classification": event.get("failure_classification") or event.get("conclusion"),
        "source": source or event.get("source") or "webhook",
        "received_at": datetime.now(timezone.utc).isoformat(),
        "status": "investigating",
    }
    if delivery_id:
        initial_record["delivery_id"] = delivery_id
    if event.get("sync_attempt") is not None:
        initial_record["sync_attempts"] = event["sync_attempt"]

    stale_seconds = int(os.getenv("FIXPILOT_INVESTIGATION_STALE_SECONDS", "900") or "900")
    claimed, base_record, claim_reason = claim_investigation(
        initial_record, stale_seconds=stale_seconds
    )
    if not claimed:
        log_event(
            _log,
            20,
            "investigation_not_claimed",
            "Skipping run because another investigation is active or already completed",
            component="main",
            repository=event.get("full_name"),
            run_id=event.get("run_id"),
            delivery_id=delivery_id,
            operation="investigate_failed_workflow",
            status="skipped",
            data={"reason": claim_reason, "run_attempt": run_attempt},
        )
        if delivery_id and claim_reason == "already_completed":
            complete_delivery(
                delivery_id,
                event_name="workflow_run",
                repository=event.get("full_name"),
                run_id=event.get("run_id"),
            )
        return

    log_event(
        _log,
        20,
        "investigation_started",
        "Investigation started",
        component="main",
        repository=event.get("full_name"),
        run_id=event.get("run_id"),
        delivery_id=delivery_id,
        operation="investigate_failed_workflow",
        status="started",
        data={"claim_reason": claim_reason, "run_attempt": run_attempt},
    )

    try:
        token_data = await get_installation_access_token(
            event["repository_name"]
        )
        token = token_data["token"]

        owner = event["owner"]
        repository = event["repository_name"]
        run_id = event["run_id"]

        run_details, jobs, logs = await asyncio.gather(
            get_workflow_run(token, owner, repository, run_id),
            get_workflow_run_jobs(token, owner, repository, run_id),
            get_workflow_run_logs(
                token,
                owner,
                repository,
                run_id,
                max_log_bytes=5_000_000,
            ),
        )

        if isinstance(logs, bytes):
            logs = logs.decode("utf-8", errors="replace")

        if not isinstance(logs, str) or not logs.strip():
            raise ValueError("GitHub returned no usable workflow logs.")

        # Preserve authoritative workflow metadata from the run itself. Webhook
        # payloads are not always complete (and reconciliation may have less).
        base_record.update(
            {
                "workflow_name": run_details.get("name") or base_record.get("workflow_name"),
                "workflow_id": run_details.get("workflow_id") or base_record.get("workflow_id"),
                "workflow_path": run_details.get("workflow_path") or base_record.get("workflow_path"),
                "event_trigger": run_details.get("event") or base_record.get("event_trigger"),
                "run_attempt": run_details.get("run_attempt") or base_record.get("run_attempt") or 1,
                "branch": run_details.get("branch") or base_record.get("branch"),
            }
        )

        commit_sha = run_details.get("commit_sha")

        if not isinstance(commit_sha, str) or not re.fullmatch(
            r"[0-9a-fA-F]{40}", commit_sha
        ):
            commit_sha = event.get("commit_sha")

        if not isinstance(commit_sha, str) or not re.fullmatch(
            r"[0-9a-fA-F]{40}", commit_sha
        ):
            commit_sha = None

        candidate_paths = extract_candidate_paths(
            logs,
            owner=owner,
            repository_name=repository,
        )
        test_paths = extract_test_paths(logs)

        # Generic repository inventory + ecosystem detection. This is driven by
        # actual files at the failing commit, never by the workflow name.
        repository_inventory: list[str] = []
        project_manifest_contents: dict[str, str] = {}
        ecosystems: list[dict] = []
        if commit_sha:
            try:
                repository_inventory = await get_repository_tree(
                    token, owner, repository, commit_sha
                )
                ecosystems = detect_ecosystems(repository_inventory)
            except Exception as exc:
                log_event(
                    _log,
                    30,
                    "repository_inventory_failed",
                    "Could not retrieve repository inventory; continuing with log-derived candidates",
                    component="main",
                    repository=event.get("full_name"),
                    run_id=run_id,
                    operation="investigate_failed_workflow",
                    status="warning",
                    data=safe_error_payload(exc, category="source_retrieval"),
                )

        retrieved_files = []
        source_retrieval_error = None
        source_discovery_warnings = []
        discovered_paths = []

        if not commit_sha:
            source_retrieval_error = "CommitShaUnavailable"
            source_discovery_warnings.append(
                "Source files were not retrieved because the failing "
                "commit SHA was unavailable. Diagnosis used logs only."
            )
        else:
            try:
                # Prioritize test files, then paths mentioned in the logs.
                initial_paths = list(
                    dict.fromkeys(test_paths + candidate_paths)
                )[:MAX_SOURCE_FILES]

                if initial_paths:
                    retrieved_files = await get_repository_file_contents(
                        token=token,
                        owner=owner,
                        repository_name=repository,
                        commit_sha=commit_sha,
                        paths=initial_paths,
                        max_files=MAX_SOURCE_FILES,
                        max_file_bytes=MAX_SOURCE_FILE_BYTES,
                    )

                discovered_paths = discover_implementation_paths(
                    retrieved_files
                )

                retrieved_paths_so_far = {
                    item.get("path")
                    for item in retrieved_files
                    if isinstance(item, dict)
                }

                remaining_slots = max(
                    0, MAX_SOURCE_FILES - len(retrieved_files)
                )

                additional_paths = [
                    path
                    for path in discovered_paths
                    if path not in retrieved_paths_so_far
                ][:remaining_slots]

                if additional_paths:
                    additional_files = await get_repository_file_contents(
                        token=token,
                        owner=owner,
                        repository_name=repository,
                        commit_sha=commit_sha,
                        paths=additional_paths,
                        max_files=len(additional_paths),
                        max_file_bytes=MAX_SOURCE_FILE_BYTES,
                    )

                    existing_paths = {
                        item.get("path")
                        for item in retrieved_files
                        if isinstance(item, dict)
                    }

                    for item in additional_files:
                        if (
                            isinstance(item, dict)
                            and item.get("path") not in existing_paths
                        ):
                            retrieved_files.append(item)
                            existing_paths.add(item.get("path"))

                manifest_candidates = [
                    path
                    for path in manifest_paths(repository_inventory, limit=6)
                    if path not in {
                        item.get("path")
                        for item in retrieved_files
                        if isinstance(item, dict)
                    }
                ][:3]
                if manifest_candidates:
                    try:
                        manifest_files = await get_repository_file_contents(
                            token=token,
                            owner=owner,
                            repository_name=repository,
                            commit_sha=commit_sha,
                            paths=manifest_candidates,
                            max_files=len(manifest_candidates),
                            max_file_bytes=MAX_SOURCE_FILE_BYTES,
                        )
                        existing_paths = {
                            item.get("path")
                            for item in retrieved_files
                            if isinstance(item, dict)
                        }
                        for entry in manifest_files:
                            if isinstance(entry, dict) and entry.get("path") not in existing_paths:
                                retrieved_files.append(entry)
                                project_manifest_contents[entry["path"]] = entry.get("content", "")
                                existing_paths.add(entry.get("path"))
                    except Exception:
                        pass

                if not retrieved_files:
                    source_retrieval_error = "NoSourceFilesRetrieved"
                    source_discovery_warnings.append(
                        "No candidate source files could be retrieved "
                        "at the failing commit. Diagnosis used logs only."
                    )
                elif discovered_paths and not any(
                    item.get("path") in discovered_paths
                    for item in retrieved_files
                    if isinstance(item, dict)
                ):
                    source_discovery_warnings.append(
                        "Import references were found, but no matching "
                        "implementation candidate was retrieved. "
                        "Diagnosis used the available logs and source."
                    )

            except Exception as exc:
                source_retrieval_error = type(exc).__name__
                source_discovery_warnings.append(
                    "Source retrieval or discovery failed. FixPilot "
                    "continued with any source already retrieved and logs."
                )

                log_event(
                    _log,
                    30,
                    "source_retrieval_failed",
                    "Repository source retrieval failed; continuing with available evidence",
                    component="main",
                    repository=event.get("full_name"),
                    run_id=run_id,
                    operation="investigate_failed_workflow",
                    status="warning",
                    data=safe_error_payload(exc, category="source_retrieval"),
                )

        source_code = format_source_context(retrieved_files)

        retrieved_paths = [
            item["path"]
            for item in retrieved_files
            if isinstance(item, dict)
            and isinstance(item.get("path"), str)
        ]

        # Day 9 Stage 3: retrieve similar historical failures from actual persisted records (advisory only).
        similar_matches = []
        historical_context = ""
        try:
            current_for_memory = {
                **base_record,
                "candidate_file_paths": candidate_paths,
                "test_file_paths": test_paths,
                "discovered_implementation_paths": discovered_paths,
                "diagnosis": {
                    "summary": "",
                    "root_cause": "",
                    "failure_category": "unknown",
                    "affected_files": list(dict.fromkeys((test_paths or []) + (candidate_paths or [])))[:12],
                    "evidence": [],
                },
            }
            similar_matches = await run_in_threadpool(find_similar_investigations, current_for_memory)
            historical_context = build_gemini_historical_context(similar_matches)
            if similar_matches:
                log_event(
                    _log,
                    20,
                    "historical_matches_found",
                    "Retrieved similar historical failures for advisory context",
                    component="main",
                    repository=event.get("full_name"),
                    run_id=run_id,
                    operation="investigate_failed_workflow",
                    status="ok",
                    data={"match_count": len(similar_matches), "investigation_ref": investigation_ref(base_record)},
                )
        except Exception as mem_exc:
            log_event(
                _log,
                30,
                "historical_memory_unavailable",
                "Historical failure memory unavailable; continuing investigation",
                component="main",
                repository=event.get("full_name"),
                run_id=run_id,
                operation="investigate_failed_workflow",
                status="warning",
                data=safe_error_payload(mem_exc, category="failure_memory"),
            )
            similar_matches = []
            historical_context = ""

        project_context = build_project_context(
            ecosystems, project_manifest_contents
        )
        validation_inventory = repository_inventory or retrieved_paths
        diagnosis = await run_in_threadpool(
            lambda: analyze_failure(
                logs,
                source_code,
                historical_context,
                validation_inventory,
                project_context=project_context,
            )
        )

        result = {
            **base_record,
            "status": "completed",
            "run_details": run_details,
            "jobs": jobs,
            "log_bytes_received": len(logs.encode("utf-8")),
            "candidate_file_paths": candidate_paths,
            "test_file_paths": test_paths,
            "discovered_implementation_paths": discovered_paths,
            "repository_inventory_count": len(repository_inventory),
            "ecosystems": summarize_for_record(ecosystems),
            "project_context": project_context,
            "source_files_retrieved": retrieved_paths,
            "source_file_count": len(retrieved_files),
            "source_context_available": bool(source_code.strip()),
            "source_retrieval_error": source_retrieval_error,
            "source_discovery_warnings": source_discovery_warnings,
            "diagnosis": diagnosis,
            "similar_historical_failures": similar_matches if isinstance(similar_matches, list) else [],
            "historical_memory": {
                "matches_count": len(similar_matches) if isinstance(similar_matches, list) else 0,
                "used_in_investigation": bool(historical_context),
                "computed_at": datetime.now(timezone.utc).isoformat(),
            },
            "completed_at": datetime.now(timezone.utc).isoformat(),
        }

        record_investigation(result)

        log_event(
            _log,
            20,
            "investigation_completed",
            "Investigation completed",
            component="main",
            repository=event["full_name"],
            run_id=run_id,
            operation="investigate_failed_workflow",
            status="completed",
            data={
                "candidate_file_paths": candidate_paths,
                "test_file_paths": test_paths,
                "discovered_implementation_paths": discovered_paths,
                "source_files_retrieved": retrieved_paths,
                "source_file_count": len(retrieved_files),
                "source_context_available": bool(source_code.strip()),
                "source_retrieval_error": source_retrieval_error,
                "confidence": diagnosis.get("confidence"),
                "summary": diagnosis.get("summary"),
            },
        )
        if delivery_id:
            complete_delivery(
                delivery_id,
                event_name="workflow_run",
                repository=event.get("full_name"),
                run_id=run_id,
            )

    except asyncio.CancelledError:
        cancelled_record = {
            **base_record,
            "status": "incomplete",
            "error": "Investigation was cancelled or exceeded its time limit.",
            "recovery_reason": "cancelled_or_timed_out",
            "completed_at": datetime.now(timezone.utc).isoformat(),
        }
        record_investigation(cancelled_record)
        log_event(
            _log,
            30,
            "investigation_cancelled",
            "Investigation task was cancelled",
            component="main",
            repository=event.get("full_name"),
            run_id=event.get("run_id"),
            operation="investigate_failed_workflow",
            status="incomplete",
            data={"recovery_reason": "cancelled_or_timed_out"},
        )
        if delivery_id:
            fail_delivery(
                delivery_id,
                error="Investigation task was cancelled or timed out.",
                event_name="workflow_run",
                repository=event.get("full_name"),
                run_id=event.get("run_id"),
            )
        raise

    except Exception as exc:
        failed_record = {
            **base_record,
            "status": "failed",
            "error": safe_error_payload(exc, category="investigation")["message"][:500],
            "completed_at": datetime.now(timezone.utc).isoformat(),
        }
        record_investigation(failed_record)

        log_event(
            _log,
            40,
            "investigation_failed",
            "Investigation failed",
            component="main",
            repository=event.get("full_name"),
            run_id=event.get("run_id"),
            operation="investigate_failed_workflow",
            status="failed",
            data=safe_error_payload(exc, category="investigation"),
        )
        if delivery_id:
            # Keep the delivery retryable. A failed investigation must not be
            # recorded as a handled delivery, otherwise a redelivery can never
            # produce the missing investigation. The failed state is preserved
            # in the investigation record (no fabricated success).
            fail_delivery(
                delivery_id,
                error=safe_error_payload(exc, category="investigation")["message"][:500],
                event_name="workflow_run",
                repository=event.get("full_name"),
                run_id=event.get("run_id"),
            )


async def run_investigation_with_timeout(
    event: dict,
    delivery_id: str | None = None,
) -> None:
    """Run an investigation under a bounded per-investigation timeout."""
    timeout = int(os.getenv("FIXPILOT_INVESTIGATION_TIMEOUT_SECONDS", "300") or "300")
    timeout = max(30, min(timeout, 3600))
    try:
        await asyncio.wait_for(
            investigate_failed_workflow(event, delivery_id), timeout=timeout
        )
    except asyncio.TimeoutError:
        # The inner task records ``incomplete`` when it receives cancellation.
        # Record the concrete timeout reason so the dashboard shows the truth.
        existing = get_investigation(
            event.get("full_name", ""),
            event.get("run_id"),
            run_attempt=event.get("run_attempt"),
        ) or {}
        existing.update(
            {
                "status": "incomplete",
                "error": f"Investigation timed out after {timeout} seconds.",
                "recovery_reason": "investigation_timeout",
                "completed_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        record_investigation(existing)
        log_event(
            _log,
            40,
            "investigation_timeout",
            "Investigation exceeded its time limit",
            component="main",
            repository=event.get("full_name"),
            run_id=event.get("run_id"),
            delivery_id=delivery_id,
            operation="investigate_failed_workflow",
            status="incomplete",
            data={"timeout_seconds": timeout, "recovery_reason": "investigation_timeout"},
        )


@app.get("/health")
def health():
    return {
        "status": "ok",
        "project": "FixPilot",
        "version": app.version,
    }


@app.post("/analyze")
def analyze(request: FailureRequest):
    try:
        return analyze_failure(
            logs=request.logs,
            source_code=request.source_code,
        )
    except Exception as exc:
        print(
            "FixPilot analysis error:",
            type(exc).__name__,
            str(exc)[:300],
        )
        raise HTTPException(
            status_code=502,
            detail=(
                "AI failure analysis could not be completed. "
                "Check the backend terminal for details."
            ),
        ) from exc


@app.get("/github/repositories")
async def list_github_repositories():
    try:
        repositories = await discover_repositories()
        return {
            "count": len(repositories),
            "repositories": repositories,
        }
    except Exception as exc:
        print(
            "FixPilot GitHub discovery error:",
            type(exc).__name__,
            str(exc)[:300],
        )
        raise HTTPException(
            status_code=502,
            detail=(
                "GitHub repository discovery failed. "
                "Check the backend terminal and GitHub App configuration."
            ),
        ) from exc


@app.get("/github/investigations")
def list_investigations():
    records = get_investigation_history()
    return {
        "count": len(records),
        "investigations": records,
    }


@app.post("/github/sync")
async def github_sync(
    lookback_runs: int | None = None,
    max_runs: int | None = None,
):
    """Reconcile recent failed workflow runs missed by webhook delivery.

    This is the same reconciliation the backend runs on startup and on its
    periodic loop; the endpoint exists for manual/demo use.
    """
    summary = await sync_recent_failed_runs(
        lookback_runs=lookback_runs,
        max_runs=max_runs,
    )
    log_event(
        _log,
        20,
        "manual_reconciliation_completed",
        "Manual GitHub reconciliation completed",
        component="main",
        operation="github_sync",
        status="completed",
        data={
            "repositories": summary.get("repositories"),
            "runs_examined": summary.get("runs_examined"),
            "failed_runs": summary.get("failed_runs"),
            "investigated": summary.get("investigated"),
            "skipped": summary.get("skipped"),
            "errors": len(summary.get("errors") or []),
        },
    )
    return summary


@app.get("/investigations/{inv_ref:path}/similar-failures")
def get_similar_failures(inv_ref: str, repository: str | None = None, run_id: str | None = None, limit: int = 5):
    """Return similar historical failures for an investigation (actual persisted SQLite records only)."""
    if not isinstance(inv_ref, str) or not inv_ref.strip():
        raise HTTPException(status_code=400, detail="investigation reference is required")
    limit = max(1, min(int(limit or 5), 10))
    investigation = resolve_investigation(inv_ref, repository=repository, run_id=run_id)
    if not investigation:
        raise HTTPException(status_code=404, detail="Investigation not found")
    try:
        matches = find_similar_investigations(investigation, limit=limit)
    except Exception as exc:
        log_event(
            _log,
            40,
            "similar_failures_lookup_failed",
            "Similar failures lookup failed",
            component="main",
            operation="similar_failures",
            status="failed",
            data=safe_error_payload(exc, category="failure_memory"),
        )
        raise HTTPException(status_code=500, detail="Failed to retrieve similar failures") from exc
    return {
        "investigation_ref": investigation_ref(investigation),
        "repository": investigation.get("repository"),
        "run_id": investigation.get("run_id"),
        "count": len(matches),
        "matches": matches,
        "source": "sqlite_investigations",
    }


class RepairProposeRequest(BaseModel):
    run_id: int | str = Field(..., description="Workflow run ID to propose a repair for")


class DebugSeedInvestigationRequest(BaseModel):
    investigation: dict = Field(..., description="Investigation record to upsert (local debug only)")


class RepairVerifyRequest(BaseModel):
    command_id: str | None = Field(default=None, description="Allowlisted verification command id")
    target: str | None = Field(default=None, description="Optional allowlisted pytest target/path")
    timeout_seconds: int | None = Field(default=None, ge=10, le=600)


@app.post("/repairs/propose")
async def create_repair(request: RepairProposeRequest):
    investigation = find_investigation_by_run_id(request.run_id)
    if not investigation:
        raise HTTPException(status_code=404, detail="Investigation not found for run_id")
    if investigation.get("status") != "completed":
        raise HTTPException(status_code=409, detail="Investigation is not completed")
    if not investigation.get("diagnosis"):
        raise HTTPException(status_code=409, detail="Investigation has no diagnosis")
    try:
        repair = await run_in_threadpool(propose_repair, investigation)
        return repair
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        log_event(_log, 40, "repair_proposal_failed", "Repair proposal failed", component="main", run_id=request.run_id, operation="repairs_propose", status="failed", data=safe_error_payload(exc, category="repair_proposal"))
        raise HTTPException(
            status_code=502,
            detail=f"Repair proposal failed: {safe_error_payload(exc, category='repair_proposal')['message'][:300]}",
        ) from exc


def _debug_endpoints_enabled() -> bool:
    return os.getenv("FIXPILOT_ENABLE_DEBUG_ENDPOINTS", "").strip().lower() in {"1", "true", "yes", "on"}


@app.post("/debug/seed-investigation")
def debug_seed_investigation(request: DebugSeedInvestigationRequest):
    if not _debug_endpoints_enabled():
        raise HTTPException(status_code=404, detail="Not found")
    # Local development helper to verify repair flow when in-memory state is empty.
    inv = dict(request.investigation or {})
    if not inv.get("run_id") or not inv.get("repository"):
        raise HTTPException(status_code=400, detail="investigation.run_id and investigation.repository are required")
    inv.setdefault("status", "completed")
    inv.setdefault("received_at", datetime.now(timezone.utc).isoformat())
    inv.setdefault("completed_at", datetime.now(timezone.utc).isoformat())
    record_investigation(inv)
    stored = find_investigation_by_run_id(inv["run_id"])
    return {"seeded": True, "investigation": stored}


@app.get("/repairs")
def get_repairs(run_id: str | None = None):
    repairs = list_repairs(run_id)
    return {"count": len(repairs), "repairs": repairs}


@app.get("/repairs/{repair_id}")
def get_repair_by_id(repair_id: str):
    repair = get_repair(repair_id)
    if not repair:
        raise HTTPException(status_code=404, detail="Repair not found")
    return repair


@app.post("/repairs/{repair_id}/approve")
def approve_repair_by_id(repair_id: str):
    try:
        rec = approve_repair(repair_id)
        log_event(_log, 20, "human_approval_recorded", "Human approval recorded (API)", component="main", repair_id=repair_id, repository=rec.get("repository") if isinstance(rec, dict) else None, run_id=rec.get("run_id") if isinstance(rec, dict) else None, operation="repairs_approve", status="approved")
        return rec
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)[:300]) from exc


@app.post("/repairs/{repair_id}/reject")
def reject_repair_by_id(repair_id: str):
    try:
        return reject_repair(repair_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/repairs/{repair_id}/cancel")
def cancel_repair_by_id(repair_id: str):
    try:
        return cancel_repair(repair_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/repairs/{repair_id}/publish")
async def publish_repair_by_id(repair_id: str):
    try:
        repair = await publish_repair(repair_id)
        status = 200 if repair.get("publish_status") in {"published", "publishing"} else 409
        # Always return 200 with state for dashboard; failures are represented in publish_status/publish_error.
        return repair
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        log_event(_log, 40, "publish_failed", "Publish request failed", component="main", repair_id=repair_id, operation="repairs_publish", status="failed", data=safe_error_payload(exc, category="publish"))
        raise HTTPException(status_code=502, detail=f"Publish failed: {safe_error_payload(exc, category='publish')['message'][:300]}") from exc


@app.get("/repairs/{repair_id}/pr-status")
async def get_repair_pr_status_by_id(repair_id: str):
    try:
        return await get_repair_pr_status(repair_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        log_event(_log, 40, "pr_ci_status_refresh_failed", "PR/CI status refresh failed", component="main", repair_id=repair_id, operation="repairs_pr_status", status="failed", data=safe_error_payload(exc, category="pr_status"))
        raise HTTPException(status_code=502, detail=f"Could not retrieve PR/check status: {safe_error_payload(exc, category='pr_status')['message'][:300]}") from exc


@app.get("/debug/github/token-diagnostics")
async def debug_github_token_diagnostics(
    repository: str,
    owner: str | None = None,
    force_refresh: bool = False,
):
    """Local diagnosis only. Returns safe GitHub App installation-token metadata.
    NEVER returns installation access tokens, JWTs, private keys, or auth headers.
    force_refresh creates a new installation token for inspection; it does not push or publish.
    Requires an explicit repository name (or owner/repo context via owner) — no default target.
    """
    if not _debug_endpoints_enabled():
        raise HTTPException(status_code=404, detail="Not found")
    if not isinstance(repository, str) or not repository.strip():
        raise HTTPException(status_code=400, detail="repository is required (explicit; no default).")
    try:
        diag = await get_installation_token_diagnostics(
            repository_name=repository.strip(),
            owner=owner,
            force_refresh=bool(force_refresh),
        )
        return {"ok": True, "diagnostics": diag}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)[:300]) from exc
    except Exception as exc:
        msg = safe_error_payload(exc, category="github_diagnostics")["message"]
        return {"ok": False, "error": msg}


@app.post("/repairs/{repair_id}/verify")
async def verify_repair_by_id(repair_id: str, request: RepairVerifyRequest | None = None):
    repair = get_repair(repair_id)
    if not repair:
        raise HTTPException(status_code=404, detail="Repair not found")
    investigation = find_investigation_by_run_id(repair.get("run_id")) if repair.get("run_id") is not None else None
    req = request or RepairVerifyRequest()
    log_event(_log, 20, "verification_started", "Verification started", component="main", repair_id=repair_id, repository=repair.get("repository"), run_id=repair.get("run_id"), operation="repairs_verify", status="started")
    try:
        result = await run_in_threadpool(
            verify_repair,
            repair_id,
            investigation,
            req.command_id,
            req.target,
            req.timeout_seconds,
        )
        vstatus = (result.get("last_verification") or {}).get("status") if isinstance(result, dict) else None
        verified = (result.get("last_verification") or {}).get("verified") if isinstance(result, dict) else None
        log_event(_log, 20, "verification_completed", "Verification completed", component="main", repair_id=repair_id, repository=result.get("repository") if isinstance(result, dict) else None, run_id=result.get("run_id") if isinstance(result, dict) else None, operation="repairs_verify", status="completed", data={"verification_status": vstatus, "verified": verified})
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)[:300]) from exc
    except Exception as exc:
        log_event(_log, 40, "verification_failed", "Verification failed", component="main", repair_id=repair_id, operation="repairs_verify", status="failed", data=safe_error_payload(exc, category="verification"))
        raise HTTPException(status_code=502, detail=f"Verification failed: {safe_error_payload(exc, category='verification')['message'][:300]}") from exc


@app.post("/github/webhook")
async def github_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
):
    if not os.getenv("GITHUB_WEBHOOK_SECRET", "").strip():
        raise HTTPException(
            status_code=503,
            detail="GitHub webhook is not configured.",
        )

    content_length = request.headers.get("content-length")

    if content_length is not None:
        try:
            declared_size = int(content_length)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="Invalid Content-Length header.",
            ) from exc

        if declared_size < 0:
            raise HTTPException(
                status_code=400,
                detail="Invalid Content-Length header.",
            ) from None

        if declared_size > MAX_WEBHOOK_PAYLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Webhook payload too large.",
            )

    payload = await request.body()

    if len(payload) > MAX_WEBHOOK_PAYLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail="Webhook payload too large.",
        )

    signature = request.headers.get("X-Hub-Signature-256")

    if not verify_signature(payload, signature):
        raise HTTPException(
            status_code=401,
            detail="Invalid webhook signature.",
        )

    event_name = request.headers.get("X-GitHub-Event", "")
    delivery_id = request.headers.get("X-GitHub-Delivery", "")

    if event_name != "workflow_run":
        log_event(_log, 20, "webhook_ignored", "Webhook ignored (unsupported event)", component="main", delivery_id=delivery_id, operation="github_webhook", status="ignored", data={"event_name": event_name, "reason": "unsupported_event"})
        return {
            "accepted": True,
            "ignored": True,
            "reason": "unsupported_event",
        }

    try:
        event = parse_workflow_run_event(payload)
        log_event(
            _log,
            20,
            "webhook_received",
            "Workflow webhook received",
            component="main",
            delivery_id=delivery_id,
            repository=event.get("full_name"),
            run_id=event.get("run_id"),
            operation="github_webhook",
            status="received",
            data={
                "action": event.get("action"),
                "conclusion": event.get("conclusion"),
                "workflow_name": event.get("workflow_name"),
                "ignored": bool(event.get("ignored")),
                "reason": event.get("reason"),
            },
        )

        if event.get("ignored"):
            log_event(_log, 20, "webhook_ignored", "Webhook ignored", component="main", delivery_id=delivery_id, repository=event.get("full_name"), run_id=event.get("run_id"), operation="github_webhook", status="ignored", data={"reason": event.get("reason")})
            return {"accepted": True, **event}

        if not claim_delivery(
            delivery_id,
            event_name=event_name,
            repository=event.get("full_name"),
            run_id=event.get("run_id"),
        ):
            log_event(_log, 20, "webhook_duplicate_delivery", "Duplicate webhook delivery detected", component="main", delivery_id=delivery_id, repository=event.get("full_name"), run_id=event.get("run_id"), operation="github_webhook", status="duplicate")
            return {
                "accepted": True,
                "duplicate": True,
                "delivery_id": delivery_id,
            }

        try:
            background_tasks.add_task(
                run_investigation_with_timeout,
                event,
                delivery_id,
            )
        except Exception as sched_exc:
            try:
                fail_delivery(
                    delivery_id,
                    error=str(sched_exc)[:500],
                    event_name=event_name,
                    repository=event.get("full_name"),
                    run_id=event.get("run_id"),
                )
            except Exception:
                pass
            log_event(_log, 40, "webhook_schedule_failed", "Failed to schedule investigation background task", component="main", delivery_id=delivery_id, repository=event.get("full_name"), run_id=event.get("run_id"), operation="github_webhook", status="failed", data=safe_error_payload(sched_exc, category="webhook_schedule"))
            raise HTTPException(status_code=500, detail="Failed to schedule investigation") from sched_exc

        log_event(
            _log,
            20,
            "webhook_accepted",
            "Webhook accepted and investigation scheduled",
            component="main",
            delivery_id=delivery_id,
            repository=event.get("full_name"),
            run_id=event.get("run_id"),
            operation="github_webhook",
            status="accepted",
            data={"workflow_name": event.get("workflow_name")},
        )

        return {
            "accepted": True,
            "duplicate": False,
            "investigation_scheduled": True,
            "repository": event["full_name"],
            "run_id": event["run_id"],
            "failure": event,
        }

    except WebhookError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc
