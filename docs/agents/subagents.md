# Subagent conventions

## Filesystem access

Create implementation worktrees inside the repository at `.worktrees/<ticket>`, never in sibling directories. Both `.worktrees/` and `.scratch/` are ignored and must not be committed.

Before starting review subagents, copy required specifications and diffs into `.scratch/review/`. Do not rely on files under `/tmp` or outside the primary repository being readable. Remove review artifacts after the review.

## Context and completion

Pass pointers to the GitHub spec and ticket, the branch, the integration baseline, and any shared notes instead of duplicating the full specification. Start each implementation with a fresh context. Compact or start a fresh top-level session at phase boundaries instead of carrying an entire multi-ticket build into every later decision.

Implementation agents implement and verify. The parent session schedules independent Standards and Spec reviews; do not nest review agents inside implementation agents.

Pull-request merges may be performed by agents once CI checks pass (squash merge, delete the branch). Keep repository permission changes, credentials, and production deployment as explicit human decisions.
