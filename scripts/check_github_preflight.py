#!/usr/bin/env python3
"""Check repository settings before development or a GHCR release."""

import argparse
import json
import re
import subprocess
import sys
from typing import Any

MINIMUM_RECOMMENDED_GH = (2, 108, 0)


class PreflightError(RuntimeError):
    pass


def gh_json(args: list[str]) -> Any:
    result = subprocess.run(
        ["gh", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise PreflightError(result.stderr.strip() or "GitHub CLI request failed")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise PreflightError("GitHub CLI returned invalid JSON") from error


def gh_version() -> tuple[int, ...]:
    result = subprocess.run(
        ["gh", "--version"], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise PreflightError("GitHub CLI is unavailable")
    match = re.search(r"gh version (\d+)\.(\d+)\.(\d+)", result.stdout)
    if match is None:
        raise PreflightError("Cannot determine GitHub CLI version")
    return tuple(int(part) for part in match.groups())


def check_release_settings(package: str) -> list[str]:
    failures: list[str] = []
    repository = gh_json(["repo", "view", "--json", "nameWithOwner,defaultBranchRef"])
    name = repository["nameWithOwner"]
    default_branch = repository["defaultBranchRef"]["name"]
    if default_branch != "main":
        failures.append(f"Default branch is {default_branch!r}; expected 'main'")
    else:
        print("[ok] Default branch is main")

    permissions = gh_json(["api", f"repos/{name}/actions/permissions/workflow"])
    workflow_permissions = permissions["default_workflow_permissions"]
    if workflow_permissions != "write":
        failures.append(
            "Actions default Workflow permissions are "
            f"{workflow_permissions!r}; required: 'write'"
        )
    else:
        print("[ok] Actions default Workflow permissions are write")

    owner = name.split("/", 1)[0]
    try:
        package_info = gh_json(["api", f"users/{owner}/packages/container/{package}"])
    except PreflightError:
        print(
            f"[warning] Cannot read GHCR package {package!r} visibility; "
            "verify it in Package settings before release"
        )
    else:
        visibility = package_info.get("visibility")
        if visibility != "public":
            failures.append(
                f"GHCR package {package!r} is {visibility!r}; expected 'public'"
            )
        else:
            print(f"[ok] GHCR package {package} is public")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", action="store_true")
    parser.add_argument("--package", default="localdb-api")
    args = parser.parse_args()

    try:
        version = gh_version()
        if version < MINIMUM_RECOMMENDED_GH:
            required = ".".join(str(part) for part in MINIMUM_RECOMMENDED_GH)
            actual = ".".join(str(part) for part in version)
            print(f"[warning] GitHub CLI {actual} is older than recommended {required}")
        if args.release:
            failures = check_release_settings(args.package)
        else:
            failures = []
    except PreflightError as error:
        print(f"[error] {error}", file=sys.stderr)
        return 1

    print(
        "Manual token checklist: Metadata read; Contents, Issues, Pull requests, "
        "Actions and Workflows read/write as needed; Administration only for setup."
    )
    if failures:
        for failure in failures:
            print(f"[error] {failure}", file=sys.stderr)
        return 1
    print("[ok] Repository preflight checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
