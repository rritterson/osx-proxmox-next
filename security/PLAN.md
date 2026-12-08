# Hardening plan

Upstream baseline: `a5366ed8c309dcb55cf019c1f75fefea5fe10655` (0.42.5).
Development branch: `harden/headless-ci`. All new commits: rritterson-codex.

1. Reproduce baseline with frozen uv dependencies and `pytest tests/`.
2. Constrain bootstrap to immutable revisions, hashed dependencies, safe fixed destinations.
3. Authenticate recovery before conversion; fail closed on OpenCore integrity and archives.
4. Extend existing VmConfig/planner/CLI with a headless CI profile, explicit networking,
   nonmutating preview, VM collision checks, and audit evidence.
5. Add focused offline regression tests; run relevant existing suites and Linux checks.
6. Document deployment/rollback, exceptions and remaining blockers; submit a PR.
7. Prepare private homelab prerequisites from records. Independent review, merge approval,
   current infrastructure observations and a pinned preview precede production authorization.

Retain upstream planner, CPU compatibility handling, adapter, component pins and EFI layout.
No production operations, runner registration, HA, migration, or network policy changes.
