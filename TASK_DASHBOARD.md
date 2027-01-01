# Local Task Dashboard

Open **Tasks** in the existing ByteFlow frontend navigation, or visit
`/dashboard` on its local frontend. This is a read-only view of the existing
autonomous browser/workspace task database, not a new task engine.

- Shows a bounded snapshot (latest 100 records), status totals across the
  stored records, step usage, local goal and permission mode.
- Search/filter the loaded snapshot or refresh explicitly. Step usage is a
  budget measurement, not the percentage of a task completed.
- Displays the core's configured default model and supported automation
  providers, not per-task model usage or live availability. No provider is
  contacted, no secret is read and no model is initialized.
- Disables the page and API while LAN sharing is enabled, even for
  authenticated LAN clients. Task metadata excludes URLs/paths, model/page
  contents, expected strings, notes and event logs.
- A missing database is a normal empty state; inaccessible/corrupt history
  is an explicit unavailable state. The dashboard does not create or migrate
  the database. Existing task management and approval rules are unchanged.

Run focused tests with `python -m pytest tests/test_task_dashboard.py`.
