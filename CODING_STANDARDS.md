# Coding standards

- Test public behavior at the agreed real-process and HTTP seams. Avoid tests coupled to private functions, classes, or internal call sequences.
- Keep each runtime default in one source of truth and pass configured values through every consumer, including startup validation.
- Keep proxy trust configuration identical to the real container network topology. A host-only test does not prove container forwarding behavior.
- Exercise the checked-in Compose deployment for changes to networking, mounts, health checks, or published ports; do not substitute a hand-built container invocation that can drift from it.
- Keep public error envelopes and domain vocabulary consistent at framework and application boundaries.
- Keep temporary worktrees, review artifacts, SQLite runtime files, and local environments out of commits.
