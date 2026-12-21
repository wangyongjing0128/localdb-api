# GitHub preflight

Run release checks before creating a version tag:

```bash
python3 scripts/check_github_preflight.py --release
```

The script verifies the default branch and Actions default Workflow permissions, and reads GHCR package visibility when the token permits it. An unreadable package produces a warning rather than a new permission requirement; the release workflow's anonymous pull remains the authoritative visibility check. The script never changes repository settings and never prints credentials.

Fine-grained token scopes cannot be reliably introspected through these checks. Confirm them manually when provisioning or rotating a token:

| Scope | When needed |
| --- | --- |
| Metadata: Read | Always |
| Contents: Read and write | Push branches and tags |
| Issues: Read and write | Issue comments, labels, and closure |
| Pull requests: Read and write | Create and update PRs |
| Actions: Read and write | Re-run failed workflows |
| Workflows: Read and write | Push workflow changes |
| Administration: Read and write | Only repository setup or settings changes |

The release workflow itself uses the short-lived `GITHUB_TOKEN`; do not add a long-lived package PAT to CI. If the preflight reports a settings problem, stop before tagging and resolve it through the authorized repository-settings process.

Use GitHub CLI 2.108.0 or newer for current JSON fields and PR editing compatibility. The script warns rather than blocks on older versions.
