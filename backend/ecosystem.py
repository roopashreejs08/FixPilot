"""Repository ecosystem detection from real files, manifests and lockfiles.

Nothing here reads workflow names. Detection is based on repository file paths
and (where available) manifest contents. The output drives source selection,
the Gemini project-context block and language-aware verification.
"""
from __future__ import annotations

import fnmatch
import json
from typing import Any, Iterable

# Each ecosystem declares marker globs, source extensions and a runner id.
ECOSYSTEMS: list[dict[str, Any]] = [
    {
        "id": "python",
        "language": "Python",
        "markers": ["pyproject.toml", "setup.py", "setup.cfg", "requirements*.txt", "Pipfile", "poetry.lock", "tox.ini", "pytest.ini"],
        "extensions": [".py", ".pyi"],
        "runner": "pytest",
        "confidence": 0.95,
    },
    {
        "id": "node",
        "language": "JavaScript/TypeScript",
        "markers": ["package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb", "tsconfig.json", "vite.config.*", "next.config.*", "deno.json"],
        "extensions": [".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte"],
        "runner": "node",
        "confidence": 0.95,
    },
    {
        "id": "java",
        "language": "Java",
        "markers": ["pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "gradlew", "gradlew.bat"],
        "extensions": [".java"],
        "runner": "java",
        "confidence": 0.95,
    },
    {
        "id": "kotlin",
        "language": "Kotlin",
        "markers": ["build.gradle.kts", "settings.gradle.kts", "pom.xml"],
        "extensions": [".kt", ".kts"],
        "runner": "kotlin",
        "confidence": 0.85,
    },
    {
        "id": "cpp",
        "language": "C/C++",
        "markers": ["CMakeLists.txt", "Makefile", "makefile", "meson.build", "configure.ac", "conanfile.txt", "conanfile.py", "vcpkg.json"],
        "extensions": [".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx"],
        "runner": "cmake",
        "confidence": 0.9,
    },
    {
        "id": "go",
        "language": "Go",
        "markers": ["go.mod", "go.sum", "go.work"],
        "extensions": [".go"],
        "runner": "go",
        "confidence": 0.98,
    },
    {
        "id": "rust",
        "language": "Rust",
        "markers": ["Cargo.toml", "Cargo.lock", "rust-toolchain", "rust-toolchain.toml"],
        "extensions": [".rs"],
        "runner": "cargo",
        "confidence": 0.98,
    },
    {
        "id": "dotnet",
        "language": "C#/.NET",
        "markers": ["*.csproj", "*.sln", "*.fsproj", "*.vbproj", "Directory.Build.props", "global.json"],
        "extensions": [".cs", ".fs", ".fsx", ".vb"],
        "runner": "dotnet",
        "confidence": 0.95,
    },
    {
        "id": "ruby",
        "language": "Ruby",
        "markers": ["Gemfile", "Gemfile.lock", "Rakefile", "*.gemspec", ".ruby-version"],
        "extensions": [".rb", ".rake", ".gemspec"],
        "runner": "ruby",
        "confidence": 0.95,
    },
    {
        "id": "php",
        "language": "PHP",
        "markers": ["composer.json", "composer.lock", "phpunit.xml", "phpunit.xml.dist"],
        "extensions": [".php", ".inc"],
        "runner": "php",
        "confidence": 0.95,
    },
    {
        "id": "dart",
        "language": "Dart/Flutter",
        "markers": ["pubspec.yaml", "pubspec.lock", "analysis_options.yaml"],
        "extensions": [".dart"],
        "runner": "dart",
        "confidence": 0.95,
    },
    {
        "id": "swift",
        "language": "Swift",
        "markers": ["Package.swift", "*.xcodeproj", "*.xcworkspace", "Podfile"],
        "extensions": [".swift"],
        "runner": "swift",
        "confidence": 0.95,
    },
    {
        "id": "scala",
        "language": "Scala",
        "markers": ["build.sbt", "project/build.properties", "*.scala"],
        "extensions": [".scala", ".sc"],
        "runner": "sbt",
        "confidence": 0.9,
    },
    {
        "id": "elixir",
        "language": "Elixir",
        "markers": ["mix.exs", "mix.lock"],
        "extensions": [".ex", ".exs"],
        "runner": "mix",
        "confidence": 0.95,
    },
]

# Manifest files worth fetching for analysis/verification (never lockfiles:
# they are noisy and large, and only their presence is needed for detection).
MANIFEST_NAMES = {
    "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt",
    "requirements-dev.txt", "requirements-test.txt", "Pipfile", "tox.ini",
    "pytest.ini", "package.json", "tsconfig.json", "pom.xml",
    "build.gradle", "build.gradle.kts", "settings.gradle",
    "settings.gradle.kts", "CMakeLists.txt", "Makefile", "meson.build",
    "go.mod", "Cargo.toml", "Gemfile", "Rakefile", "composer.json",
    "phpunit.xml", "phpunit.xml.dist", "pubspec.yaml", "Package.swift",
    "build.sbt", "mix.exs", "global.json", "Directory.Build.props",
}


def _match(path: str, patterns: Iterable[str]) -> list[str]:
    basename = path.rsplit("/", 1)[-1]
    hits = []
    for pattern in patterns:
        if fnmatch.fnmatch(basename.lower(), pattern.lower()) or fnmatch.fnmatch(path.lower(), pattern.lower()):
            hits.append(pattern)
    return hits


def detect_ecosystems(file_paths: Iterable[str]) -> list[dict[str, Any]]:
    """Return detected ecosystems ordered by confidence and evidence count."""
    paths = [p for p in (file_paths or []) if isinstance(p, str) and p.strip()]
    lowered = [p.replace("\\", "/") for p in paths]
    extensions: dict[str, int] = {}
    for path in lowered:
        name = path.rsplit("/", 1)[-1]
        if "." in name:
            ext = "." + name.rsplit(".", 1)[-1].lower()
            extensions[ext] = extensions.get(ext, 0) + 1

    detected: list[dict[str, Any]] = []
    claimed_extensions: set[str] = set()
    for eco in ECOSYSTEMS:
        marker_hits: list[str] = []
        for path in lowered:
            marker_hits.extend(_match(path, eco["markers"]))
        marker_hits = sorted(set(marker_hits))
        ext_hits = [ext for ext in eco["extensions"] if extensions.get(ext)]
        if not marker_hits and not ext_hits:
            continue
        # Kotlin and Scala legitimately share Gradle markers; avoid marking them
        # as primary purely from a Gradle file unless their source exists.
        if eco["id"] in {"kotlin", "scala"} and not ext_hits:
            continue
        confidence = float(eco["confidence"])
        if not marker_hits:
            confidence = min(confidence, 0.6)
        if marker_hits and ext_hits:
            confidence = min(0.99, confidence + 0.02)
        claimed_extensions.update(ext_hits)
        detected.append(
            {
                "id": eco["id"],
                "language": eco["language"],
                "runner": eco["runner"],
                "confidence": round(confidence, 2),
                "markers": marker_hits[:20],
                "source_extensions": ext_hits,
                "evidence": (marker_hits + [p for p in lowered if p.rsplit(".", 1)[-1].lower() in {e.lstrip(".") for e in ext_hits}])[:20],
            }
        )

    detected.sort(key=lambda item: (-item["confidence"], -len(item["evidence"]), item["id"]))
    return detected


def primary_ecosystem(detected: list[dict[str, Any]]) -> dict[str, Any] | None:
    return detected[0] if detected else None


def manifest_paths(file_paths: Iterable[str], *, limit: int = 6) -> list[str]:
    """Pick a bounded set of relevant manifest paths from a repository tree."""
    out: list[str] = []
    for path in file_paths or []:
        if not isinstance(path, str):
            continue
        name = path.rsplit("/", 1)[-1]
        if name in MANIFEST_NAMES or name.endswith((".csproj", ".fsproj", ".vbproj", ".sln")):
            if path not in out:
                out.append(path)
        if len(out) >= limit:
            break
    return out


def build_project_context(detected: list[dict[str, Any]], manifests: dict[str, str] | None = None) -> str:
    """Build a compact, factual project-context block for the Gemini prompt."""
    if not detected:
        return (
            "PROJECT CONTEXT: no recognized ecosystem markers were found in the "
            "retrieved repository inventory. Do not assume Python or any other "
            "language; base conclusions on the logs and retrieved files."
        )
    lines = ["PROJECT CONTEXT (detected from repository files, not workflow names):"]
    for eco in detected[:5]:
        lines.append(
            f"- {eco['language']} ({eco['id']}): confidence {eco['confidence']}, "
            f"markers={', '.join(eco['markers'][:6]) or 'source files only'}"
        )
    if manifests:
        lines.append("KEY MANIFESTS (retrieved at the failing commit):")
        for path, content in list(manifests.items())[:4]:
            snippet = content.strip().replace("\r\n", "\n")[:1200]
            lines.append(f"--- {path} ---\n{snippet}")
    return "\n".join(lines)


def summarize_for_record(detected: list[dict[str, Any]]) -> dict[str, Any]:
    primary = primary_ecosystem(detected)
    return {
        "detected": detected,
        "primary": primary,
        "languages": [e["language"] for e in detected],
        "primary_runner": primary.get("runner") if primary else None,
    }


def detection_from_json(text: str) -> list[dict[str, Any]]:
    """Best-effort parse of persisted detection metadata (advisory only)."""
    try:
        data = json.loads(text)
    except Exception:
        return []
    if isinstance(data, list):
        return [d for d in data if isinstance(d, dict)]
    if isinstance(data, dict) and isinstance(data.get("detected"), list):
        return [d for d in data["detected"] if isinstance(d, dict)]
    return []
