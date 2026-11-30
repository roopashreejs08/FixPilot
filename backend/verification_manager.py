"""Language-aware Docker verification for repair branches.

The runner is selected from actual project files (manifests, lockfiles, build
configuration), never from the workflow name. Verification always compares a
clean baseline worktree against the repaired worktree in the same prepared
image, and never reports success unless the real test command ran.

Supported runners are declared explicitly. An unrecognised ecosystem returns a
clear ``unsupported`` verification result instead of silently running pytest.
"""
from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import tomllib  # Python 3.11+
except Exception:  # pragma: no cover
    tomllib = None

from repair_manager import REPAIR_REPO_PATH, get_repair, _record_repair, _run_git, get_repo_path_for_repair

# Allowlisted Python test commands (kept for API/backwards compatibility).
ALLOWLISTED_COMMANDS: dict[str, dict[str, Any]] = {
    "pytest-q": {
        "id": "pytest-q",
        "argv": ["python", "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider"],
        "display": "python -m pytest -q --tb=short",
        "description": "Run pytest (quiet, short tracebacks)",
        "runner": "pytest",
    },
    "pytest-targeted": {
        "id": "pytest-targeted",
        "argv_prefix": ["python", "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider"],
        "display": "python -m pytest -q --tb=short <target>",
        "description": "Run pytest on a specific allowlisted test target",
        "requires_target": True,
        "runner": "pytest",
    },
}

BASE_IMAGE = os.getenv("FIXPILOT_VERIFY_BASE_IMAGE", "python:3.12-slim").strip() or "python:3.12-slim"
PYTEST_SPEC = os.getenv("FIXPILOT_PYTEST_SPEC", "pytest==8.3.5").strip() or "pytest==8.3.5"
PREP_IMAGE_PREFIX = os.getenv("FIXPILOT_VERIFY_IMAGE_PREFIX", "fixpilot-verify").strip() or "fixpilot-verify"
DEFAULT_TIMEOUT_SECONDS = int(os.getenv("FIXPILOT_VERIFY_TIMEOUT_SECONDS", "180"))
MAX_TIMEOUT_SECONDS = 600
MAX_OUTPUT_CHARS = 20_000
MAX_VERIFY_ATTEMPTS_PER_REPAIR = int(os.getenv("FIXPILOT_MAX_VERIFY_ATTEMPTS", "3"))
PREP_TIMEOUT_SECONDS = int(os.getenv("FIXPILOT_VERIFY_PREP_TIMEOUT_SECONDS", "600"))
MAX_PREP_FILE_BYTES = 2_000_000

# Pinned images. Overridable for air-gapped deployments via env, but never
# floating tags by default.
def _image_env(name: str, default: str) -> str:
    return (os.getenv(name) or default).strip() or default


RUNNER_IMAGES = {
    "pytest": _image_env("FIXPILOT_VERIFY_IMAGE_PYTHON", BASE_IMAGE),
    "node": _image_env("FIXPILOT_VERIFY_IMAGE_NODE", "node:20-bookworm-slim"),
    "maven": _image_env("FIXPILOT_VERIFY_IMAGE_MAVEN", "maven:3.9-eclipse-temurin-21"),
    "gradle": _image_env("FIXPILOT_VERIFY_IMAGE_GRADLE", "gradle:8.7-jdk21"),
    "go": _image_env("FIXPILOT_VERIFY_IMAGE_GO", "golang:1.22-bookworm"),
    "cargo": _image_env("FIXPILOT_VERIFY_IMAGE_RUST", "rust:1.79-bookworm"),
    "cmake": _image_env("FIXPILOT_VERIFY_IMAGE_CPP", "gcc:13-bookworm"),
    "dotnet": _image_env("FIXPILOT_VERIFY_IMAGE_DOTNET", "mcr.microsoft.com/dotnet/sdk:8.0"),
    "ruby": _image_env("FIXPILOT_VERIFY_IMAGE_RUBY", "ruby:3.3-slim"),
    "php": _image_env("FIXPILOT_VERIFY_IMAGE_PHP", "php:8.3-cli"),
    "dart": _image_env("FIXPILOT_VERIFY_IMAGE_DART", "dart:3.4"),
    "swift": _image_env("FIXPILOT_VERIFY_IMAGE_SWIFT", "swift:5.10"),
    "sbt": _image_env("FIXPILOT_VERIFY_IMAGE_SCALA", "sbtscala/scala-sbt:eclipse-temurin-21.0.2_13_1.9.9_2.13.14"),
    "mix": _image_env("FIXPILOT_VERIFY_IMAGE_ELIXIR", "elixir:1.17-slim"),
}

_IGNORED_DIRS = {".git", "node_modules", "vendor", "target", "build", "dist", "out", ".venv", "venv", "__pycache__", ".idea", ".gradle"}

_lock = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _truncate(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if not isinstance(text, str):
        text = str(text)
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...[truncated {len(text) - limit} chars]..."


def _docker_available() -> tuple[bool, str]:
    try:
        r = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if r.returncode == 0:
            return True, (r.stdout or "").strip()
        msg = (r.stderr or r.stdout or "").strip()
        return False, msg[:500]
    except FileNotFoundError:
        return False, "docker CLI not found"
    except Exception as e:
        return False, str(e)[:500]


def _is_safe_test_target(target: str) -> bool:
    if not isinstance(target, str) or not target.strip():
        return False
    t = target.strip().replace("\\", "/")
    if t.startswith("/") or t.startswith("-") or ".." in t.split("/") or "\x00" in t:
        return False
    if any(ch in t for ch in [";", "&", "|", "`", "$", ">", "<", "\n", "\r"]):
        return False
    if not all(ch.isalnum() or ch in "._/-::[]" for ch in t) or len(t) > 200:
        return False
    return bool(re.search(r"\.(py|js|ts|tsx|jsx|go|rs|java|kt|rb|php|cs|dart|swift|scala)\b|/|::", t))


def resolve_allowlisted_command(investigation: dict[str, Any] | None, requested: str | None = None, target: str | None = None) -> dict[str, Any]:
    """Resolve a Python allowlisted command (legacy API).

    New callers should use :func:`detect_verification_plan`, which inspects the
    actual project. This function remains for compatibility and is only used
    when the detected plan is Python.
    """
    inv = investigation or {}
    primary = (inv.get("ecosystems") or {}).get("primary_runner") if isinstance(inv.get("ecosystems"), dict) else None
    cmd_id = (requested or "").strip()
    if not cmd_id:
        if primary not in (None, "pytest"):
            raise ValueError(
                f"Project ecosystem uses '{primary}' verification; Python pytest is not applicable"
            )
        tpaths = inv.get("test_file_paths") or []
        if isinstance(tpaths, list) and tpaths:
            cand = next((p for p in tpaths if isinstance(p, str) and p.endswith((".py", ".pyi")) and _is_safe_test_target(p)), None)
            if cand:
                target = target or cand
                cmd_id = "pytest-targeted"
        if not cmd_id:
            cmd_id = "pytest-q"
    spec = ALLOWLISTED_COMMANDS.get(cmd_id)
    if not spec:
        raise ValueError(f"Command '{cmd_id}' is not allowlisted")
    if spec.get("requires_target"):
        if not target or not _is_safe_test_target(target):
            spec = ALLOWLISTED_COMMANDS["pytest-q"]
            target = None
            cmd_id = "pytest-q"
    argv = list(spec.get("argv") or [])
    if not argv and spec.get("argv_prefix"):
        argv = list(spec["argv_prefix"]) + [str(target)]
    return {
        "command_id": cmd_id,
        "argv": argv,
        "display": spec["display"] + (f" {target}" if spec.get("requires_target") and target else ""),
        "target": target,
        "runner": spec.get("runner"),
    }


def _project_relative_files(source_dir: Path, *, limit: int = 20_000) -> list[str]:
    """List repository-relative files without following ignored vendor dirs."""
    out: list[str] = []
    try:
        for root, dirs, files in os.walk(source_dir):
            dirs[:] = [d for d in dirs if d not in _IGNORED_DIRS]
            rel_root = Path(root).relative_to(source_dir)
            for name in files:
                rel = (rel_root / name).as_posix() if str(rel_root) != "." else name
                out.append(rel)
                if len(out) >= limit:
                    return out
    except Exception:
        return out
    return out


def _has(paths: set[str], *names: str) -> bool:
    return any(name in paths for name in names)


def _node_package_manager(paths: set[str]) -> str:
    if "pnpm-lock.yaml" in paths:
        return "pnpm"
    if "yarn.lock" in paths:
        return "yarn"
    return "npm"


def _python_argv(investigation: dict[str, Any] | None, target: str | None) -> dict[str, Any]:
    try:
        return resolve_allowlisted_command(investigation, None, target)
    except ValueError:
        return resolve_allowlisted_command(None, "pytest-q")


def detect_verification_plan(
    source_dir: Path,
    investigation: dict[str, Any] | None = None,
    requested: str | None = None,
    target: str | None = None,
) -> dict[str, Any]:
    """Select a verification runner from the actual project layout."""
    files = _project_relative_files(source_dir)
    paths = set(files)
    lower = {p.lower() for p in files}

    def result(runner: str, command_id: str, argv: list[str], display: str, reason: str) -> dict[str, Any]:
        return {
            "supported": True,
            "runner": runner,
            "command_id": command_id,
            "argv": argv,
            "display": display,
            "reason": reason,
            "image": RUNNER_IMAGES.get(runner, BASE_IMAGE),
            "project_files_examined": len(files),
        }

    def unsupported(reason: str, runner: str | None = None) -> dict[str, Any]:
        return {
            "supported": False,
            "runner": runner,
            "command_id": requested,
            "argv": [],
            "display": "",
            "reason": reason,
            "image": RUNNER_IMAGES.get(runner or "", None),
            "project_files_examined": len(files),
        }

    requested = (requested or "").strip() or None

    # Explicit Python commands are only valid for Python projects.
    has_python = any(p.endswith((".py", ".pyi")) for p in lower) or _has(
        paths, "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "Pipfile", "tox.ini"
    )
    if requested in {"pytest-q", "pytest-targeted"}:
        if not has_python:
            return unsupported(
                "Python pytest verification was requested, but no Python project files were detected.",
                "pytest",
            )
        cmd = _python_argv(investigation, target)
        return result("pytest", cmd["command_id"], cmd["argv"], cmd["display"], "explicit_pytest")

    if has_python:
        cmd = _python_argv(investigation, target)
        return result("pytest", cmd["command_id"], cmd["argv"], cmd["display"], "python_project_detected")

    if "package.json" in paths:
        pm = _node_package_manager(paths)
        argv = [pm, "test"] if pm in {"npm", "pnpm"} else ["yarn", "test"]
        return result("node", f"{pm}-test", argv, " ".join(argv), f"{pm}_project_detected")

    if "pom.xml" in paths:
        return result("maven", "maven-test", ["mvn", "-B", "-q", "test"], "mvn -B -q test", "maven_project_detected")
    if _has(paths, "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts"):
        gradlew = "./gradlew" if "gradlew" in paths else "gradle"
        return result("gradle", "gradle-test", [gradlew, "--no-daemon", "test"], f"{gradlew} --no-daemon test", "gradle_project_detected")
    if "go.mod" in paths:
        return result("go", "go-test", ["go", "test", "./..."], "go test ./...", "go_project_detected")
    if "Cargo.toml" in paths:
        return result("cargo", "cargo-test", ["cargo", "test", "--all", "--quiet"], "cargo test --all --quiet", "cargo_project_detected")
    if _has(paths, "CMakeLists.txt", "meson.build", "Makefile", "makefile"):
        if "CMakeLists.txt" in paths:
            script = "cmake -S . -B build && cmake --build build && ctest --test-dir build --output-on-failure"
            return result("cmake", "cmake-test", ["sh", "-lc", script], script, "cmake_project_detected")
        return result("cmake", "make-test", ["make", "test"], "make test", "make_project_detected")
    if any(p.endswith((".csproj", ".fsproj", ".vbproj")) for p in lower) or any(p.endswith(".sln") for p in lower):
        return result("dotnet", "dotnet-test", ["dotnet", "test", "--nologo"], "dotnet test --nologo", "dotnet_project_detected")
    if _has(paths, "Gemfile", "Rakefile") or any(p.endswith(".gemspec") for p in lower):
        if any(p.startswith("spec/") for p in lower) and "Gemfile.lock" in paths:
            return result("ruby", "rspec", ["bundle", "exec", "rspec"], "bundle exec rspec", "ruby_rspec_detected")
        return result("ruby", "rake-test", ["bundle", "exec", "rake", "test"], "bundle exec rake test", "ruby_project_detected")
    if _has(paths, "composer.json", "phpunit.xml", "phpunit.xml.dist"):
        if "composer.json" in paths:
            return result("php", "composer-test", ["composer", "test"], "composer test", "php_project_detected")
        return result("php", "phpunit", ["vendor/bin/phpunit"], "vendor/bin/phpunit", "phpunit_detected")
    if "pubspec.yaml" in paths:
        argv = ["flutter", "test"] if "flutter" in {"".join(_read_small(source_dir / "pubspec.yaml"))} else ["dart", "test"]
        return result("dart", "dart-test", argv, " ".join(argv), "dart_project_detected")
    if "Package.swift" in paths:
        return result("swift", "swift-test", ["swift", "test"], "swift test", "swift_project_detected")
    if _has(paths, "build.sbt", "project/build.properties"):
        return result("sbt", "sbt-test", ["sbt", "-batch", "test"], "sbt -batch test", "scala_project_detected")
    if _has(paths, "mix.exs", "mix.lock"):
        return result("mix", "mix-test", ["mix", "test"], "mix test", "elixir_project_detected")

    return unsupported(
        "No supported build/test ecosystem was detected from the repository files. "
        "Verification is unsupported for this project instead of running a guessed command."
    )


def _read_small(path: Path, limit: int = 200_000) -> str:
    try:
        data = path.read_bytes()
        return data[:limit].decode("utf-8", errors="replace")
    except Exception:
        return ""


def _is_under_root(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except Exception:
        return False


def _ensure_baseline_worktree(commit_sha: str, repo_path: Path | None = None) -> Path:
    root = Path(os.getenv("FIXPILOT_REPAIR_WORKTREE_ROOT", r"C:\FixPilot\repos\worktrees")).resolve()
    root.mkdir(parents=True, exist_ok=True)
    safe_sha = re.sub(r"[^0-9a-fA-F]", "", str(commit_sha or ""))[:12] or "unknown"
    path = (root / f"baseline_{safe_sha}").resolve()
    if not _is_under_root(path, root):
        raise RuntimeError("Refusing to create baseline worktree outside configured root")
    repo = (repo_path or REPAIR_REPO_PATH).resolve()
    if path.exists() and (path / ".git").exists():
        return path
    if path.exists():
        if not _is_under_root(path, root):
            raise RuntimeError("Refusing to remove path outside configured worktree root")
        shutil.rmtree(path, ignore_errors=True)
    _run_git(["worktree", "add", "--detach", str(path), commit_sha], repo)
    return path


def _is_safe_requirements_text(text: str) -> bool:
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("-"):
            return False
        low = line.lower()
        if any(tok in low for tok in ["git+", "http://", "https://", "file:", "svn+", "hg+", "bzr+"]):
            return False
        if "\\" in raw:
            return False
        if not re.fullmatch(r"[A-Za-z0-9_\-\.\[\],=<>!~\s;\"'@:/()+*#]+", raw.strip()):
            return False
    return True


def _discover_dependency_spec(source_dir: Path) -> dict[str, Any]:
    """Discover Python dependency declarations (manifest-only; no setup.py execution)."""
    warnings: list[str] = []
    manifests: list[dict[str, str]] = []
    for name in ["requirements-test.txt", "requirements-dev.txt", "requirements.txt"]:
        p = source_dir / name
        if p.is_file():
            try:
                txt = p.read_text(encoding="utf-8", errors="replace")
            except Exception as e:
                return {"ok": False, "error": f"Failed reading {name}: {str(e)[:200]}", "manifests": [], "warnings": warnings}
            if not _is_safe_requirements_text(txt):
                return {
                    "ok": False,
                    "error": (
                        f"{name} contains unsupported/unsafe directives for automated preparation "
                        "(e.g. -r/-e/-- options, VCS/URL/file installs). "
                        "Use a simple pinned requirements file or configure verification dependencies explicitly."
                    ),
                    "manifests": [],
                    "warnings": warnings,
                }
            manifests.append({"type": "requirements", "name": name, "content": txt})
            break

    pyproject = source_dir / "pyproject.toml"
    if not manifests and pyproject.is_file():
        if tomllib is None:
            warnings.append("pyproject.toml found but TOML parser unavailable; skipping.")
        else:
            try:
                data = tomllib.loads(pyproject.read_text(encoding="utf-8", errors="replace"))
            except Exception as e:
                return {"ok": False, "error": f"Failed parsing pyproject.toml: {str(e)[:200]}", "manifests": [], "warnings": warnings}
            deps: list[str] = []
            proj = data.get("project") if isinstance(data, dict) else None
            if isinstance(proj, dict):
                for item in (proj.get("dependencies") or []):
                    if isinstance(item, str):
                        deps.append(item.strip())
                opt = proj.get("optional-dependencies") or {}
                if isinstance(opt, dict):
                    for key in ["test", "tests", "dev"]:
                        vals = opt.get(key) or []
                        if isinstance(vals, list):
                            for item in vals:
                                if isinstance(item, str):
                                    deps.append(item.strip())
            safe_deps = []
            for d in deps:
                if not d:
                    continue
                low = d.lower()
                if any(tok in low for tok in ["git+", "http://", "https://", "file:", "svn+", "hg+", "bzr+"]):
                    return {
                        "ok": False,
                        "error": "pyproject.toml contains URL/VCS dependencies that are not allowed for automated verification prep.",
                        "manifests": [],
                        "warnings": warnings,
                    }
                safe_deps.append(d)
            if safe_deps:
                content = "\n".join(sorted(set(safe_deps))) + "\n"
                manifests.append({"type": "pyproject-extracted", "name": "pyproject.toml", "content": content})
            elif pyproject.is_file():
                warnings.append("pyproject.toml found but no safe [project] dependencies/optional test deps extracted; not executing build/install scripts.")

    if (source_dir / "setup.py").is_file() or (source_dir / "setup.cfg").is_file():
        if not manifests:
            warnings.append("setup.py/setup.cfg detected; FixPilot does not execute untrusted install scripts. Add a safe requirements.txt or pyproject [project].dependencies for automated dep prep.")

    return {"ok": True, "manifests": manifests, "warnings": warnings, "no_manifest": len(manifests) == 0}


def _read_prep_files(source_dir: Path, names: list[str]) -> dict[str, str]:
    files: dict[str, str] = {}
    for name in names:
        p = source_dir / name
        if not p.is_file():
            continue
        try:
            data = p.read_bytes()[:MAX_PREP_FILE_BYTES]
        except Exception:
            continue
        if b"\x00" in data:
            continue
        files[name] = data.decode("utf-8", errors="replace")
    return files


def _ecosystem_prep(source_dir: Path, runner: str) -> tuple[dict[str, str], list[str], list[str]]:
    warnings: list[str] = []
    files: dict[str, str] = {}
    commands: list[str] = []
    if runner == "node":
        names = ["package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", ".yarnrc.yml", ".npmrc"]
        files = _read_prep_files(source_dir, names)
        if "pnpm-lock.yaml" in files:
            commands.append("corepack enable && pnpm install --frozen-lockfile --ignore-scripts")
        elif "yarn.lock" in files:
            commands.append("corepack enable && yarn install --frozen-lockfile --ignore-scripts")
        elif "package-lock.json" in files:
            commands.append("npm ci --ignore-scripts")
        else:
            commands.append("npm install --ignore-scripts")
    elif runner == "go":
        files = _read_prep_files(source_dir, ["go.mod", "go.sum"])
        if files:
            commands.append("go mod download")
        else:
            warnings.append("go.mod not found in the baseline worktree; dependency preparation skipped.")
    elif runner == "cargo":
        files = _read_prep_files(source_dir, ["Cargo.toml", "Cargo.lock"])
        if files:
            commands.append("cargo fetch --locked" if "Cargo.lock" in files else "cargo fetch")
    elif runner == "dotnet":
        files = _read_prep_files(source_dir, ["global.json", "Directory.Build.props", "Directory.Packages.props"])
        # ``dotnet test`` restores project packages itself; running ``dotnet
        # restore`` in an image that has no project files would fail. The NuGet
        # package cache still lives in the image, so test execution is isolated.
        warnings.append("dotnet verification restores NuGet packages during the test command.")
    elif runner == "ruby":
        files = _read_prep_files(source_dir, ["Gemfile", "Gemfile.lock", ".ruby-version"])
        if "Gemfile" in files:
            commands.append("bundle install --jobs 4 --retry 2")
    elif runner == "php":
        files = _read_prep_files(source_dir, ["composer.json", "composer.lock"])
        if "composer.json" in files:
            commands.append("composer install --no-interaction --no-scripts --prefer-dist")
    elif runner == "dart":
        files = _read_prep_files(source_dir, ["pubspec.yaml", "pubspec.lock"])
        commands.append("dart pub get")
    elif runner == "swift":
        files = _read_prep_files(source_dir, ["Package.swift", "Package.resolved"])
        commands.append("swift package resolve")
    elif runner == "mix":
        files = _read_prep_files(source_dir, ["mix.exs", "mix.lock"])
        commands.append("mix deps.get")
    elif runner in {"maven", "gradle", "cmake", "sbt"}:
        # These images include the toolchain; dependency resolution happens
        # during the test command itself.
        warnings.append(f"{runner} verification resolves dependencies during the test command.")
    else:
        warnings.append(f"No dependency preparation configured for runner '{runner}'.")
    return files, commands, warnings


def _build_dependency_spec(source_dir: Path, runner: str | None) -> dict[str, Any]:
    runner = runner or "pytest"
    if runner == "pytest":
        disc = _discover_dependency_spec(source_dir)
        if not disc.get("ok"):
            return disc
        manifests = list(disc.get("manifests") or [])
        warnings = list(disc.get("warnings") or [])
        extra_specs: list[str] = []
        manifest_blob = "\n".join(m.get("content", "") for m in manifests).lower()
        if re.search(r"(^|\s)pytest([<>=!~\[]|\s|$)", manifest_blob) is None:
            extra_specs.append(PYTEST_SPEC)
            warnings.append(f"Added pinned test runner dependency for verification: {PYTEST_SPEC}")
        if disc.get("no_manifest"):
            warnings.append("No supported dependency manifest found; using pinned fallback test dependency only (project runtime deps may be missing).")
        spec_text = (
            f"base={BASE_IMAGE}\nrunner={runner}\n" +
            "\n---\n".join([f"{m['type']}:{m['name']}\n{m['content']}" for m in manifests]) +
            "\n---extra---\n" + "\n".join(extra_specs)
        )
        tag_hash = hashlib.sha256(spec_text.encode("utf-8", errors="replace")).hexdigest()[:12]
        return {
            "ok": True,
            "manifests": manifests,
            "extra_specs": extra_specs,
            "warnings": warnings,
            "image": f"{PREP_IMAGE_PREFIX}:{tag_hash}",
            "base_image": BASE_IMAGE,
            "spec_hash": tag_hash,
            "prep_commands": [],
            "files": {},
            "runner": runner,
        }

    base_image = RUNNER_IMAGES.get(runner, BASE_IMAGE)
    files, commands, warnings = _ecosystem_prep(source_dir, runner)
    spec_text = f"base={base_image}\nrunner={runner}\n" + "\n".join(f"{k}\n{v}" for k, v in sorted(files.items())) + "\n" + "\n".join(commands)
    tag_hash = hashlib.sha256(spec_text.encode("utf-8", errors="replace")).hexdigest()[:12]
    return {
        "ok": True,
        "manifests": [],
        "extra_specs": [],
        "warnings": warnings,
        "image": f"{PREP_IMAGE_PREFIX}:{tag_hash}",
        "base_image": base_image,
        "spec_hash": tag_hash,
        "prep_commands": commands,
        "files": files,
        "runner": runner,
    }


def _image_exists(image: str) -> bool:
    r = subprocess.run(["docker", "image", "inspect", image], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.returncode == 0


def _prepare_verification_image(spec: dict[str, Any]) -> dict[str, Any]:
    ok, info = _docker_available()
    if not ok:
        return {"ok": False, "error": f"Docker unavailable: {info}", "image": spec.get("image")}
    image = spec["image"]
    if _image_exists(image):
        return {"ok": True, "image": image, "cached": True, "base_image": spec.get("base_image"), "warnings": spec.get("warnings", [])}

    base_image = spec.get("base_image") or BASE_IMAGE
    manifests = spec.get("manifests") or []
    extra_specs = spec.get("extra_specs") or []
    prep_commands = list(spec.get("prep_commands") or [])
    prep_files = spec.get("files") or {}
    with tempfile.TemporaryDirectory(prefix="fixpilot-verify-prep-") as td:
        tdir = Path(td)
        dockerfile_lines = [f"FROM {base_image}", "ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONDONTWRITEBYTECODE=1", "WORKDIR /opt/fixpilot"]
        pip_parts: list[str] = []
        for m in manifests:
            if m.get("type") in {"requirements", "pyproject-extracted"}:
                fname = "requirements.txt" if m.get("type") == "requirements" else "pyproject-deps.txt"
                (tdir / fname).write_text(m.get("content", ""), encoding="utf-8")
                dockerfile_lines.append(f"COPY {fname} /opt/fixpilot/{fname}")
                pip_parts.append(f"python -m pip install --no-cache-dir -r /opt/fixpilot/{fname}")
        if extra_specs:
            (tdir / "extra-requirements.txt").write_text("\n".join(extra_specs) + "\n", encoding="utf-8")
            dockerfile_lines.append("COPY extra-requirements.txt /opt/fixpilot/extra-requirements.txt")
            pip_parts.append("python -m pip install --no-cache-dir -r /opt/fixpilot/extra-requirements.txt")

        for name, content in prep_files.items():
            safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", name)
            (tdir / safe_name).write_text(content, encoding="utf-8")
            dockerfile_lines.append(f"COPY {safe_name} /opt/fixpilot/{safe_name}")

        all_runs = pip_parts + prep_commands
        if not all_runs:
            dockerfile_lines.append("RUN echo 'no dependency preparation required'")
        else:
            dockerfile_lines.append("RUN " + " && ".join(all_runs))
        dockerfile_lines.append("WORKDIR /work")
        (tdir / "Dockerfile").write_text("\n".join(dockerfile_lines) + "\n", encoding="utf-8")

        try:
            proc = subprocess.run(
                ["docker", "build", "-t", image, "-f", str(tdir / "Dockerfile"), str(tdir)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=PREP_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as e:
            out = (e.stdout or "") if isinstance(e.stdout, str) else ""
            err = (e.stderr or "") if isinstance(e.stderr, str) else ""
            return {"ok": False, "error": "Dependency preparation timed out.", "image": image, "stdout": _truncate(out), "stderr": _truncate(err)}
        except Exception as e:
            return {"ok": False, "error": f"Dependency preparation failed: {str(e)[:300]}", "image": image}

    if proc.returncode != 0:
        return {
            "ok": False,
            "error": "Failed to build verification image/dependencies.",
            "image": image,
            "stdout": _truncate(proc.stdout or ""),
            "stderr": _truncate(proc.stderr or ""),
            "exit_code": proc.returncode,
        }
    return {"ok": True, "image": image, "cached": False, "base_image": base_image, "warnings": spec.get("warnings", []), "stdout": _truncate(proc.stdout or ""), "stderr": _truncate(proc.stderr or "")}


def _run_in_docker(source_dir: Path, argv: list[str], timeout_seconds: int, image: str) -> dict[str, Any]:
    ok, info = _docker_available()
    if not ok:
        return {
            "status": "error",
            "error": f"Docker unavailable: {info}",
            "exit_code": None,
            "timed_out": False,
            "stdout": "",
            "stderr": _truncate(info),
            "image": image,
        }
    src = str(source_dir.resolve()).replace("\\", "/")
    container_name = f"fixpilot-verify-{uuid.uuid4().hex[:12]}"
    # Python dependencies are installed into site-packages during image prep.
    # Node/PHP/Dart/Swift/Elixir keep some dependencies inside the project dir,
    # so copy any prepared local artifacts into the throwaway /work checkout.
    copy_artifacts = (
        "for d in node_modules vendor .dart_tool .build deps _build; do "
        "if [ -e /opt/fixpilot/$d ] && [ ! -e /work/$d ]; then "
        "cp -a /opt/fixpilot/$d /work/; fi; done"
    )
    inner_cmd = (
        "cp -a /src/. /work && cd /work && "
        + copy_artifacts
        + " && "
        + " ".join(shlex.quote(a) for a in argv)
    )
    docker_cmd = [
        "docker", "run", "--rm",
        "--name", container_name,
        "--network", "none",
        "--memory", "512m",
        "--cpus", "1.0",
        "--pids-limit", "256",
        "--security-opt", "no-new-privileges",
        "-v", f"{src}:/src:ro",
        "-w", "/work",
        image,
        "sh", "-lc", inner_cmd,
    ]
    started = _now_iso()
    timed_out = False
    try:
        proc = subprocess.run(
            docker_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
        )
        stdout, stderr, code = proc.stdout or "", proc.stderr or "", proc.returncode
    except subprocess.TimeoutExpired as e:
        timed_out = True
        stdout = (e.stdout or "") if isinstance(e.stdout, str) else (e.stdout.decode("utf-8", "replace") if e.stdout else "")
        stderr = (e.stderr or "") if isinstance(e.stderr, str) else (e.stderr.decode("utf-8", "replace") if e.stderr else "")
        code = None
        stderr = (stderr + "\n[FixPilot] Verification timed out.").strip()
        # Kill the container; the docker client timeout does not stop it.
        try:
            subprocess.run(
                ["docker", "rm", "-f", container_name],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
        except Exception:
            pass
    except Exception as e:
        return {"status": "error", "error": str(e)[:500], "exit_code": None, "timed_out": False, "stdout": "", "stderr": _truncate(str(e)), "started_at": started, "completed_at": _now_iso(), "image": image}
    finished = _now_iso()
    passed = (code == 0) and not timed_out
    return {
        "status": "passed" if passed else ("timeout" if timed_out else "failed"),
        "exit_code": code,
        "timed_out": timed_out,
        "stdout": _truncate(stdout),
        "stderr": _truncate(stderr),
        "started_at": started,
        "completed_at": finished,
        "image": image,
    }


def _actual_test_run(r: dict[str, Any] | None) -> bool:
    if not isinstance(r, dict):
        return False
    return r.get("status") in {"passed", "failed", "timeout"}


def verify_repair(repair_id: str, investigation: dict[str, Any] | None = None, command_id: str | None = None, target: str | None = None, timeout_seconds: int | None = None) -> dict[str, Any]:
    with _lock:
        repair = get_repair(repair_id)
        if not repair:
            raise ValueError("Repair not found")
        status = repair.get("status")
        if status in {"rejected", "cancelled", "failed"}:
            raise ValueError(f"Repair cannot be verified from status '{status}'")
        attempts = int(repair.get("verification_attempts") or 0)
        if attempts >= MAX_VERIFY_ATTEMPTS_PER_REPAIR:
            raise ValueError(f"Verification attempt cap reached ({MAX_VERIFY_ATTEMPTS_PER_REPAIR})")
        worktree = repair.get("worktree_path")
        if not worktree or not Path(worktree).exists():
            raise ValueError("Repair worktree is not available (it may have been cleaned up). Propose a new repair.")
        commit_sha = repair.get("commit_sha")
        if not commit_sha:
            raise ValueError("Repair is missing commit_sha")

        timeout = min(max(int(timeout_seconds or DEFAULT_TIMEOUT_SECONDS), 10), MAX_TIMEOUT_SECONDS)
        plan = detect_verification_plan(Path(worktree), investigation, command_id, target)
        verification_id = f"ver_{uuid.uuid4().hex[:12]}"

        repair["verification_attempts"] = attempts + 1
        repair["last_verification_status"] = "running"
        repair["updated_at"] = _now_iso()
        _record_repair(repair)

    if not plan.get("supported"):
        record = {
            "verification_id": verification_id,
            "repair_id": repair_id,
            "run_id": repair.get("run_id"),
            "status": "unsupported",
            "verified": False,
            "command": {
                "command_id": plan.get("command_id"),
                "argv": [],
                "display": "",
                "runner": plan.get("runner"),
            },
            "reason": plan.get("reason"),
            "project_files_examined": plan.get("project_files_examined"),
            "comparison": {
                "baseline_status": "not_run",
                "repaired_status": "not_run",
                "improved": False,
                "original_failure_reproduced": False,
                "fix_verified": False,
                "reasons": ["verification_unsupported", "test_command_not_run"],
                "same_environment": False,
                "environment_image": None,
            },
            "created_at": _now_iso(),
        }
        with _lock:
            latest = get_repair(repair_id) or repair
            latest["last_verification"] = record
            latest["last_verification_status"] = "unsupported"
            latest["verification_unsupported"] = True
            latest["verified"] = False
            latest["updated_at"] = _now_iso()
            _record_repair(latest)
        return {"repair": get_repair(repair_id), "verification": record}

    cmd = {
        "command_id": plan["command_id"],
        "argv": plan["argv"],
        "display": plan["display"],
        "target": target,
        "runner": plan["runner"],
    }
    repair["verification_unsupported"] = False

    # Preparation phase (separate from network-isolated test execution)
    repo_path = get_repo_path_for_repair(repair, investigation)
    baseline_dir = _ensure_baseline_worktree(commit_sha, repo_path)
    dep_spec = _build_dependency_spec(baseline_dir, cmd.get("runner"))
    prep: dict[str, Any]
    if not dep_spec.get("ok"):
        prep = {"ok": False, **dep_spec}
    else:
        prep = _prepare_verification_image(dep_spec)
        prep["spec_hash"] = dep_spec.get("spec_hash")
        prep["base_image"] = dep_spec.get("base_image")
        prep["warnings"] = list({*(dep_spec.get("warnings") or []), *(prep.get("warnings") or [])})
        prep["manifests"] = [m.get("name") for m in (dep_spec.get("manifests") or [])]

    baseline: dict[str, Any]
    repaired: dict[str, Any]
    if not prep.get("ok"):
        err = prep.get("error") or "Verification environment preparation failed."
        baseline = {"status": "error", "error": err, "exit_code": None, "timed_out": False, "stdout": _truncate(prep.get("stdout", "")), "stderr": _truncate((prep.get("stderr") or "") or err), "image": prep.get("image")}
        repaired = {"status": "error", "error": err, "exit_code": None, "timed_out": False, "stdout": "", "stderr": _truncate(err), "image": prep.get("image")}
    else:
        image = prep["image"]
        baseline = _run_in_docker(baseline_dir, cmd["argv"], timeout, image)
        repaired = _run_in_docker(Path(worktree), cmd["argv"], timeout, image)

    baseline_ran = _actual_test_run(baseline)
    repaired_ran = _actual_test_run(repaired)
    baseline_failed = baseline.get("status") == "failed"
    baseline_timed_out = baseline.get("status") == "timeout"
    baseline_passed = baseline.get("status") == "passed"
    repaired_passed = repaired.get("status") == "passed"
    original_failure_reproduced = bool(baseline_ran and baseline_failed)
    verified = bool(prep.get("ok") and baseline_ran and repaired_ran and original_failure_reproduced and repaired_passed)

    reasons: list[str] = []
    if not prep.get("ok"):
        reasons.append("dependency_preparation_failed")
    if prep.get("ok") and not baseline_ran:
        reasons.append("baseline_execution_error")
    if prep.get("ok") and not repaired_ran:
        reasons.append("repaired_execution_error")
    if baseline_passed:
        reasons.append("baseline_passed_unexpectedly")
    if baseline_timed_out:
        reasons.append("baseline_timed_out_not_treated_as_reproduction")
    elif baseline.get("timed_out"):
        reasons.append("baseline_timed_out")
    if repaired.get("timed_out"):
        reasons.append("repaired_timed_out")
    if verified:
        reasons.append("baseline_failed_and_repaired_passed")

    comparison = {
        "baseline_status": baseline.get("status"),
        "repaired_status": repaired.get("status"),
        "improved": bool(original_failure_reproduced and repaired_passed),
        "original_failure_reproduced": original_failure_reproduced,
        "baseline_passed_unexpectedly": bool(baseline_passed),
        "fix_verified": verified,
        "reasons": reasons,
        "same_environment": bool(prep.get("ok") and baseline.get("image") and baseline.get("image") == repaired.get("image")),
        "environment_image": prep.get("image") or baseline.get("image") or repaired.get("image"),
    }

    record = {
        "verification_id": verification_id,
        "repair_id": repair_id,
        "run_id": repair.get("run_id"),
        "status": "verified" if verified else "failed",
        "command": cmd,
        "timeout_seconds": timeout,
        "preparation": {k: prep.get(k) for k in ["ok", "image", "cached", "base_image", "spec_hash", "manifests", "warnings", "error", "exit_code"] if k in prep},
        "baseline": {**baseline, "target": "failing_commit", "commit_sha": commit_sha},
        "repaired": {**repaired, "target": "repair_worktree", "worktree_path": worktree},
        "comparison": comparison,
        "verified": verified,
        "created_at": _now_iso(),
    }

    with _lock:
        latest = get_repair(repair_id) or repair
        latest["last_verification"] = record
        latest["last_verification_status"] = "verified" if verified else "verification_failed"
        latest["verified"] = verified
        latest["updated_at"] = _now_iso()
        if verified and latest.get("status") in {"proposed", "approved"}:
            latest["status"] = "verified"
        elif not verified and latest.get("status") in {"proposed", "approved"}:
            latest["status"] = "verification_failed"
        _record_repair(latest)

    return {"repair": get_repair(repair_id), "verification": record}
