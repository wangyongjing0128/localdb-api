# Publishing a versioned GHCR release

Releases publish one immutable-by-convention Linux x86_64 application image to GitHub Container Registry (GHCR). The automation stops at registry verification: it has no deployment-server credentials and never changes a running deployment, Nginx, or Source Database.

## 1. Prepare an explicit version

Use a stable semantic version `X.Y.Z`. The Git tag is `vX.Y.Z`, while the image tag is `X.Y.Z`; for example, Git tag `v0.1.1` publishes `ghcr.io/wangyongjing0128/localdb-api:0.1.1`. The workflow never publishes `latest` or moving major/minor tags.

Before tagging a release:

1. Choose the next version deliberately; do not reuse a published version for different content.
2. Set `project.version` in `pyproject.toml` to `X.Y.Z` and the Compose `image:` tag to the same `X.Y.Z`. Update the version in deployment examples and review the release changes.
3. Integrate and commit those changes. The release workflow rejects a tag whose version does not match both `pyproject.toml` and `compose.yaml`.
4. Run `python3 scripts/check_github_preflight.py --release` and resolve every reported settings failure before tagging. Also review the manual token checklist in [GitHub preflight](agents/github-preflight.md); the script cannot introspect every Fine-grained token scope.
5. Create and push the reviewed `vX.Y.Z` tag through the repository's normal maintainer process. The tag push triggers `.github/workflows/release.yml` for that exact commit.

Only full `vX.Y.Z` tags are accepted. Tags with omitted components, leading-zero components, suffixes, or other formats fail before tests or publication.

## 2. Let the checks and publication finish

The release run performs these steps in order:

1. Validate the tag and pinned deployment version, validate Compose, install the hash-locked development environment from `requirements-dev.lock`, run Ruff and strict mypy, and run the full pytest suite.
2. Build a `linux/amd64` image with version, source, and commit OCI labels, then run the established `tests/container_smoke.py` Compose/real-process/public-HTTP check. A failed test or smoke check prevents publication.
3. Log in to GHCR with the run's short-lived `GITHUB_TOKEN` and push only the explicit version tag. Only the publication job has `packages: write`; all jobs otherwise retain only `contents: read`. Checkout credentials are not persisted, no long-lived registry PAT is required, and the token is passed only to the masked Docker login action.
4. In a separate job with no registry credentials, pull that exact tag using an empty Docker configuration, verify its architecture/version/commit labels, and run the same container HTTP smoke test against the anonymously pulled image.

Follow the run in GitHub Actions and inspect any failed step. A release is **verified only after the complete release run is green**, including the anonymous-pull job. A successful image push alone is not sufficient verification.

## 3. Make the GHCR package public once

GHCR package visibility is separate from repository visibility. A newly created package can be private even though this repository is public. The least-privilege `GITHUB_TOKEN` deliberately is not given package-administration rights, so an authorized repository/package owner must perform this one-time operation:

1. After the publication job creates the `localdb-api` GHCR package, open its **Package settings** on GitHub.
2. Use **Change visibility** to make `localdb-api` **public**, following GitHub's confirmation flow. Do not make deployment-specific databases or configuration part of any image.
3. If the first run's anonymous-pull check failed while the package was private, select **Re-run failed jobs** in that run after changing visibility. The already-successful publication job need not push again; the fresh verification job must pull anonymously and pass its HTTP smoke test.

Subsequent releases use the same public package. If anonymous access fails again, stop rather than adding a PAT or deployment credentials to the workflow, and review the package visibility and image name.

## 4. Independent public-pull proof

From an x86_64 Docker host, clone the exact release tag and use an empty `DOCKER_CONFIG` to prove that no existing GHCR login is involved. This example verifies `0.1.1`; substitute the selected version consistently in all three places.

```bash
git clone --depth 1 --branch v0.1.1 \
  https://github.com/wangyongjing0128/localdb-api.git
cd localdb-api
VERSION=0.1.1
IMAGE="ghcr.io/wangyongjing0128/localdb-api:${VERSION}"
ANONYMOUS_DOCKER_CONFIG="$(mktemp -d)"
DOCKER_CONFIG="$ANONYMOUS_DOCKER_CONFIG" docker pull "$IMAGE"
python3 tests/container_smoke.py "$IMAGE"
rm -rf "$ANONYMOUS_DOCKER_CONFIG"
```

The smoke test requires only Python 3's standard library in addition to Docker and the Compose plugin. It checks the real Compose deployment's `amd64` image, non-root identity, host networking with loopback-only Uvicorn, read-only configuration and live WAL storage with setgid/group-only permissions, atomic YAML replacement after restart, one application process, distinct forwarded-client rate-limit buckets, and Published Query responses over public HTTP. Record the successful Actions run and this public-pull evidence before calling a new release verified.

Deployment operators can then follow [the deployment guide](deployment.md). Upgrades and rollbacks are deliberate operator actions: select the desired explicit tag, pull it, update Compose, recreate the service, and verify health. This release workflow never performs those actions automatically.
