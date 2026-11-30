import json
from types import SimpleNamespace

import pytest

import repair_manager


def plan_response(files, title="Minimal repair"):
    return SimpleNamespace(
        text=json.dumps({"title": title, "rationale": "Because evidence.", "files": files})
    )


def change(path, action="update", content="value = 1\n"):
    return {"path": path, "action": action, "content": content}


def make_plan(monkeypatch, files):
    monkeypatch.setattr(
        repair_manager,
        "_generate_response",
        lambda prompt: plan_response(files),
    )


def init_repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "main.py").write_text("value = 1\n", encoding="utf-8")
    repair_manager._run_git(["init"], repo)
    repair_manager._run_git(["config", "user.email", "test@example.com"], repo)
    repair_manager._run_git(["config", "user.name", "Test"], repo)
    repair_manager._run_git(["add", "."], repo)
    repair_manager._run_git(["commit", "-m", "init"], repo)
    sha = repair_manager._run_git(["rev-parse", "HEAD"], repo).stdout.strip()
    return repo, sha


INVESTIGATION = {
    "repository": "owner/repo",
    "commit_sha": "0" * 40,
    "diagnosis": {"affected_files": ["app/main.py"]},
}


def test_update_to_existing_commit_path_is_allowed(monkeypatch, tmp_path):
    repo, sha = init_repo(tmp_path)
    make_plan(monkeypatch, [change("app/main.py")])

    plan = repair_manager._generate_patch_plan(
        INVESTIGATION,
        {"commit_sha": sha, "file_paths": []},
        repo,
    )

    assert [item["path"] for item in plan["files"]] == ["app/main.py"]
    assert plan["path_validation"]["available"] is True
    assert plan["path_validation"]["source"] == "git_ls_tree"
    assert plan["path_validation"]["updated_paths"] == ["app/main.py"]


def test_update_to_missing_commit_path_is_rejected(monkeypatch, tmp_path):
    repo, sha = init_repo(tmp_path)
    make_plan(monkeypatch, [change("app/ghost.py")])

    with pytest.raises(ValueError, match="do not exist at the failing commit"):
        repair_manager._generate_patch_plan(
            INVESTIGATION,
            {"commit_sha": sha, "file_paths": []},
            repo,
        )


def test_create_action_is_allowed_for_new_file(monkeypatch, tmp_path):
    repo, sha = init_repo(tmp_path)
    make_plan(monkeypatch, [change("app/new_module.py", action="create")])

    plan = repair_manager._generate_patch_plan(
        INVESTIGATION,
        {"commit_sha": sha, "file_paths": []},
        repo,
    )

    assert plan["path_validation"]["created_paths"] == ["app/new_module.py"]
    assert plan["path_validation"]["updated_paths"] == []


def test_evidence_fallback_rejects_unverified_update(monkeypatch):
    make_plan(monkeypatch, [change("app/ghost.py")])

    with pytest.raises(ValueError, match="do not exist at the failing commit"):
        repair_manager._generate_patch_plan(
            INVESTIGATION,
            {"commit_sha": "abc1234", "file_paths": ["app/main.py"]},
            None,
        )


def test_evidence_fallback_allows_verified_update(monkeypatch):
    make_plan(monkeypatch, [change("app/main.py")])

    plan = repair_manager._generate_patch_plan(
        INVESTIGATION,
        {"commit_sha": "abc1234", "file_paths": ["app/main.py"]},
        None,
    )

    assert plan["path_validation"]["source"] == "investigation_evidence"
    assert plan["path_validation"]["available"] is True


def test_validation_is_marked_unavailable_without_any_inventory(monkeypatch):
    make_plan(monkeypatch, [change("app/main.py")])

    plan = repair_manager._generate_patch_plan(
        {"repository": "owner/repo", "diagnosis": {}},
        {"commit_sha": "abc1234", "file_paths": []},
        None,
    )

    assert plan["path_validation"]["available"] is False
    assert plan["path_validation"]["source"] == "unavailable"


def test_prioritized_evidence_uses_verified_paths_only():
    investigation = {
        "diagnosis": {
            "affected_files": ["app/main.py"],
            "unverified_affected_files": ["app/ghost.py"],
        },
        "test_file_paths": ["tests/test_main.py"],
        "source_files_retrieved": ["app/main.py"],
        "discovered_implementation_paths": ["app/util.py"],
        "candidate_file_paths": ["app/other.py"],
    }

    paths = repair_manager._prioritize_evidence_paths(investigation)

    assert paths[0] == "app/main.py"
    assert "app/ghost.py" not in paths
    assert paths == [
        "app/main.py",
        "tests/test_main.py",
        "app/util.py",
        "app/other.py",
    ]


def test_list_repo_paths_at_commit_reads_tree(tmp_path):
    repo, sha = init_repo(tmp_path)

    paths = repair_manager._list_repo_paths_at_commit(sha, repo)

    assert "app/main.py" in paths


def test_list_repo_paths_at_unknown_commit_returns_empty(tmp_path):
    repo, _ = init_repo(tmp_path)

    assert repair_manager._list_repo_paths_at_commit("f" * 40, repo) == set()
