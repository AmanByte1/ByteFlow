# Coding workflow journal (foundation)

A local, durable controller for a general-purpose coding assistant, independent
of Android Studio, VS Code, Companion, chat UI or a specific model. Inspired by
the typed action/observation design in the [OpenHands SDK](https://docs.openhands.dev/sdk/guides/custom-tools)
and the edit/test/fix feedback loop described by [Aider](https://aider.chat/docs/usage/lint-test.html).

## Lifecycle

1. Select a trusted workspace via a caller's actual workspace chooser and create
   a task using its scope fingerprint. Record the hash of a concrete plan.
2. Present an exact diff for human review. `propose_edit` records only its
   digest; `approve` records the exact review receipt. `claim` atomically
   transitions the approved action to running once. The trusted external
   editor applies the approved diff and verifies the actual workspace patch.
3. Propose an exact build/test recipe with verification criterion **tests**,
   **artifact**, or **process**. Human review and atomic claim are again required.
   A build-only task can skip editing.
4. The trusted runner reports actual exit code and typed observation, including
   a positive passing test count or verified artifact digest when applicable.
   Zero exit alone only meets an explicitly reviewed process-exit criterion.
5. A failed or unverified result requires operator-approved bounded repair.
   The repaired plan, patch and recipe receive fresh review receipts. Missing
   dependencies use a separate review and claim of a concrete preparation
   scope; the journal itself never installs packages or downloads anything.
6. A cancellation request remains pending until an executor outcome is
   observed. On interruption/recovery, outcomes remain unknown. An operator
   must reconcile workspace/process state before a fresh repair plan.
   The journal never replays actions and rejects stale receipts.

All transitions use SQLite transactions with immediate write locking. A task
has at most five repair attempts; dependency retries and recovery consume
the same budget. Each action claim is single-use; an observer cannot complete
a task unless the current action and recipe receipts match.

## Trust and data

This module is **not** executable tooling or an authorization server. It
accepts SHA-256 digests and bounded typed observations, not raw model actions.
An integration must keep operator approval and trusted executor/observer calls
outside model control, retain and display the actual review artifacts, compute
digests from actual bytes, check the workspace scope at execution, and never
grant direct arbitrary Python or SQLite access to the model. Operator flags
do not authenticate identity; exposing these methods as model tools defeats
their purpose. The controller does not run shell commands, apply patches,
perform network operations, launch an IDE, generate screenshots or publish code.
The project-runner and scoped editor are separate adapters to integrate.

The database contains state names, receipt and evidence digests, counters,
timestamps and numeric return codes only. No paths, filenames, goals, raw
patches, source, API keys, terminal logs or arbitrary error strings are
stored. Secure the local DB/backup as owner-private; hashing is not
encryption. The journal cannot itself guarantee the correctness or provenance
of observations; integrations must verify actual artifacts and test counts.

Run `python -m pytest tests/test_coding_workflow.py`. Tests verify transactional
claims, typed evidence gates, stale receipts, no replay, cancellation, separate
dependency review, bounded repair and persistence. They use explicitly
synthetic observations to test the journal's logic, not a live coding model.
