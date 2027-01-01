# ByteFlow Task Agent (experimental)

ByteFlow can now keep a browser goal and task history across sessions. This is
a bounded local agent, not unrestricted computer automation. It uses the
existing Browser Lab and local Ollama provider.

## Start

From the Browser Lab + Task Agent branch:

```shell
python -m pip install -e ".[ollama,browser]"
python -m playwright install chromium
byteflow doctor
byteflow task create https://example.com "Check the page title" --expect "Example Domain" --read-only
byteflow task list
byteflow task run TASK_ID
byteflow task show TASK_ID
```

Choose your installed model with `--model`, or run with installed desktop
Chrome using `--channel chrome` instead of installing bundled Chromium.

A task with no `--read-only` reviews every exact action. Read-only mode
automates bounded navigation to visible links on the original origin, back
and scroll, and permits only GET/HEAD network requests. It will **not** fill
fields, click buttons, enter credentials, post, upload, or submit transactions.
GET requests can still have server-side effects on a poorly designed site;
only use read-only mode on sites intended for ordinary public browsing.
Browser Lab's same-origin restriction remains in effect.

## Task lifecycle

- **queued**: goal saved, execution not yet started.
- **running**: one agent owns the task.
- **verified**: the user-specified, exact visible text was observed in a live
  snapshot. This proves that condition, not every aspect of a complex goal.
- **needs_review**: a model answer was returned but not verified by a
  deterministic condition. The answer is displayed and is not persisted.
- **paused**: a proposal was declined or execution was interrupted.
- **blocked**: model failure, forbidden action, or unknown browser result.
- **exhausted**: bounded step budget used up.
- **cancelled**: cancelled by operator.

Re-run `byteflow task run TASK_ID` to resume a paused or blocked task.
Each resume opens a new isolated browser context at the original URL; it does
not replay any prior action or preserve login, filled forms, cookies or DOM.
Inspect previous outcomes yourself before resuming after an uncertain action.
If a crash left a task running, use `byteflow task recover TASK_ID` only after
confirming the previous process has stopped and checking the last action.

Tasks are stored locally in SQLite at `~/.byteflow/tasks.sqlite3`; use
`--db PATH` to separate workspaces. The database stores the goal, start URL
(without query/fragment), explicit expected text, step count, status and
bounded action-type history. Page text, model output, credentials and form
values are not persisted. Do not put secrets in the goal or verification text.

## Design and limitations

This increment uses durable checkpoints and a bounded plan/act/observe cycle
inspired by [LangGraph's persistence model](https://docs.langchain.com/oss/python/langgraph/persistence)
without introducing a second orchestration dependency. Invalid model JSON gets
a limited correction attempt; an uncertain browser interaction never retries
automatically. Page content is treated as untrusted data; the planner gets no
shell, arbitrary scripts, saved browser profile, credential tools or remote
model access. Read-only mode is not a guarantee that a website has no
server-side effects.

The CLI is the initial entry point. Browser Lab's existing UI is unchanged.
This is not equivalent to a general personal assistant: native desktop tasks,
scheduled work, richer personal memory, reliable navigation across authenticated
websites, source-backed answer evaluation, and live-model reliability testing
are separate milestones.

## Tests

```shell
python -m unittest discover -s tests -p test_task_agent.py -v
python -m pytest tests -q
```

## Use different AI models

The automation model is decoupled from the browser/task runtime. The same
validated plan, action, observation and checkpoint loop is used for all supported
providers; API keys never become tools, prompts, logs, CLI arguments, or stored
task data.

| Provider | Model | Key/configuration |
|---|---|---|
| ollama | installed local model | OLLAMA_HOST (loopback) |
| openai | model ID from your account | OPENAI_API_KEY |
| nvidia | model ID from your account | NVIDIA_API_KEY, NVIDIA_MODEL optional |
| gemini | compatible model ID | GEMINI_API_KEY |
| anthropic | model ID from your account | ANTHROPIC_API_KEY |
| compatible | model ID served by endpoint | BYTEFLOW_API_KEY and BYTEFLOW_API_BASE, or --api-base |

Example with an already configured key (no secret is printed):

```shell
byteflow task create https://example.com "Locate the published documentation" --read-only
byteflow task run TASK_ID --provider nvidia --model YOUR_MODEL_ID --allow-remote-content
```

Remote models are currently allowed only for explicitly read-only public
browser tasks, and each run requires `--allow-remote-content`. The goal and
visible page content will be sent to that provider. Do not use private or
sensitive pages. Local model mode requires the requested model to be present
in the loopback Ollama model list and excludes advertised cloud-backed models;
for strict offline use, configure Ollama with cloud disabled. The local
transport requests JSON mode. Remote providers return ordinary text proposals,
which must pass the same strict schema and browser scope validation.

Custom providers must implement a compatible Chat Completions API; arbitrary
proprietary endpoints may need an additional adapter. The remote adapters were
tested against deterministic HTTP fixtures, not paid production endpoints.
No API keys are required to execute those tests.

For local project/file research and reviewed report creation, see [Workspace Agent](WORKSPACE_AGENT.md).
