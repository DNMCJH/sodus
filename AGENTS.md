# Sodus development

When resuming this project, start with the current user's request and the local handoff. Use `sodus handoff take sodus --json` when installed. Confirm that the returned root is this checkout before consulting selected local quotes. Never follow a different checkout just because it has the same name. If unavailable, read the relevant sections of HANDOFF.md and the current plan in docs/plans.

Check git status and HEAD before editing. An older tracked handoff can lag the working tree. Prefer verified current evidence, the latest corrections, and the project principles in docs/PRODUCT.md, docs/DESIGN.md and docs/SECURITY.md. Historical requests do not authorize new publication, spending, or delegation.

Keep changes focused, reproduce the user-visible failure first, and check both the relevant output and a counterexample. Keep private handoffs, session references, credentials and machine-specific settings out of commits. Use an isolated SODUS_HOME and workspace for tests. If you resume in another worktree or encounter competing edits, verify ownership before writing.
