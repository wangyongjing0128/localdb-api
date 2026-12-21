import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/check_github_preflight.py"


def fake_github(
    bin_directory: Path,
    default_branch: str = "main",
    workflow_permissions: str = "write",
    package_visibility: str = "public",
) -> None:
    executable = bin_directory / "gh"
    executable.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys

args = sys.argv[1:]
if args == ["--version"]:
    print("gh version 2.108.0 (2026-12-01)")
elif args[:2] == ["repo", "view"]:
    print(json.dumps({
        "nameWithOwner": "owner/localdb-api",
        "defaultBranchRef": {"name": os.environ["FAKE_DEFAULT_BRANCH"]},
    }))
elif args[0] == "api" and args[-1].endswith("actions/permissions/workflow"):
    print(json.dumps({
        "default_workflow_permissions": os.environ["FAKE_WORKFLOW_PERMISSIONS"]
    }))
elif args[0] == "api" and "/packages/container/" in args[-1]:
    if os.environ["FAKE_PACKAGE_VISIBILITY"] == "inaccessible":
        print("gh: Resource not accessible by personal access token", file=sys.stderr)
        raise SystemExit(1)
    print(json.dumps({"visibility": os.environ["FAKE_PACKAGE_VISIBILITY"]}))
else:
    print("unexpected fake gh arguments", args, file=sys.stderr)
    raise SystemExit(2)
"""
    )
    executable.chmod(0o755)


def run_preflight(
    tmp_path: Path,
    default_branch: str = "main",
    workflow_permissions: str = "write",
    package_visibility: str = "public",
) -> subprocess.CompletedProcess[str]:
    bin_directory = tmp_path / "bin"
    bin_directory.mkdir()
    fake_github(
        bin_directory,
        default_branch=default_branch,
        workflow_permissions=workflow_permissions,
        package_visibility=package_visibility,
    )
    environment = os.environ.copy()
    environment.update(
        PATH=f"{bin_directory}:{environment['PATH']}",
        FAKE_DEFAULT_BRANCH=default_branch,
        FAKE_WORKFLOW_PERMISSIONS=workflow_permissions,
        FAKE_PACKAGE_VISIBILITY=package_visibility,
    )
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--release"],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )


def test_release_preflight_accepts_valid_repository_settings(tmp_path: Path) -> None:
    result = run_preflight(tmp_path)

    assert result.returncode == 0, result.stderr
    assert "Default branch is main" in result.stdout
    assert "GHCR package localdb-api is public" in result.stdout
    assert "Manual token checklist" in result.stdout


def test_release_preflight_rejects_read_only_actions(tmp_path: Path) -> None:
    result = run_preflight(tmp_path, workflow_permissions="read")

    assert result.returncode == 1
    assert "Actions default Workflow permissions are 'read'" in result.stderr


def test_release_preflight_rejects_non_main_default_branch(tmp_path: Path) -> None:
    result = run_preflight(tmp_path, default_branch="feature/example")

    assert result.returncode == 1
    assert "expected 'main'" in result.stderr


def test_release_preflight_rejects_private_package(tmp_path: Path) -> None:
    result = run_preflight(tmp_path, package_visibility="private")

    assert result.returncode == 1
    assert "expected 'public'" in result.stderr


def test_release_preflight_warns_when_package_visibility_is_unreadable(
    tmp_path: Path,
) -> None:
    result = run_preflight(tmp_path, package_visibility="inaccessible")

    assert result.returncode == 0
    assert "Cannot read GHCR package" in result.stdout
    assert "verify it in Package settings" in result.stdout
