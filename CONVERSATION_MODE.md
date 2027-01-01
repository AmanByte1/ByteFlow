# Unified ByteFlow Companion

Start the single Companion chat with `byteflow companion --model llama3`. A verified locally installed Ollama model is the default. The existing draggable outer robot stays unchanged. There are no required browser/task tabs or mode selectors; enter natural requests in chat and review only the relevant action. The gear opens optional settings, and advanced legacy actions remain accessible through the explicitly selected `--legacy-tools` workflow. Legacy CLI commands continue to work.

The current conversation uses bounded, ephemeral, role-separated context. Old memory, documents, plugins and tool output are not automatically attached. Local model changes retain in-memory chat context; remote provider changes require explicit approval and clear previous chat context. Optional providers include OpenAI, NVIDIA, Gemini, Anthropic and an explicit compatible endpoint; remote use requires `--allow-remote-content` and only sends current conversation turns. Browser and workspace task execution require the local Ollama provider. No tool output or local files are silently sent to the remote chat model.

## Example requests from the one chat

- "Check https://example.com for Example Domain": propose a read-only browser task; after approval the existing Playwright agent runs a bounded task and returns actual status.
- 'Review folder "/path/to/project" and save "report.md"': propose a local project scope. Approve research first, review and approve the exact new draft separately before the actual write and read-back verification.
- "Open browser https://example.com": review the URL before launching the optional embedded Chromium module with a fixed subprocess argument list. This is a manual browser window, not the autonomous Playwright session.
- "Monitor https://example.com for Example Domain every 5 minutes": if the scheduler module is installed, save a read-only schedule after approval, up to twelve checks, stop when exact text appears. No background service is installed: use the existing scheduler tick or local OS scheduler to run due checks.
- "Search the web for Python tutorials": approve the exact query sent to a read-only public search service, then receive source URLs and search snippets; sources are not claimed visited.
- "Research the web for Python packaging | Python official documentation": sends the reviewed query plan (up to three queries) and opens up to three public source pages. Evidence IDs, source links, excerpts, and limitations return locally to chat. No automatic factual agreement or model synthesis is claimed.
- "Remember language = Hinglish", "remember project ByteFlow: model = Ollama", "show saved memory", "forget memory 1": local explicit memory only, voice writes require typed approval, no automatic model disclosure.
- "Check public GitHub repository AmanByte1/ByteFlow": approve a read-only public metadata lookup; repository and source links appear in chat. No account sign-in or writes.
- "Find leads in Ahmedabad": approved read-only discovery returns search-result candidates marked needs_review. It does not claim qualified prospects and never sends outreach.
- "Show my tasks", "show schedules", "stop" or "reset chat": inspect persisted task/schedule status or manage conversation state without switching screens.

The deterministic natural-language parser is intentionally bounded. Ambiguous requests go to ordinary conversation, not execution. The old explicit /task, /workspace, /browser, /confirm, /cancel and /reset commands remain usable. No arbitrary command, credential operation, submission, desktop macro or external message is executed by the new model output. Approve or reject only the displayed review card. Typed approval or the card button is required; voice cannot approve. Stale card tokens cannot approve a newer scope. After completion, results appear in the same chat.

## Optional private personalization

Launch with `byteflow companion --model llama3 --personal-profile "/path/to/private/profile.json"` (choose an installed local model). The profile is loaded only by the dedicated verified loopback Ollama plain-chat path, never automatically provided to tools, search services or remote model APIs. The profile must be outside the repository and editable by its owner. Switching from local to remote or back clears chat context. Disable by omitting the flag; no credentials or other people’s private data in the file.

## Voice and verification boundaries

Use the in-chat **Hands-free conversation** toggle for the existing Vosk continuous listener, or the microphone button for push-to-talk. Install the optional `byteflow[voice]` dependencies, download an appropriate-language Vosk model, and connect a microphone; optional OS TTS uses pyttsx3. Headphones are recommended. CLI boot flags `--voice` and `--conversation-mode --voice-output` still work. Recognized utterances arriving during assistant TTS are dropped to reduce echo, not certified acoustic echo cancellation. Speech recognition and TTS accuracy, latency and visual layout require physical testing.

Stop discards pending model replies, asks the bounded local task to stop and rejects any unapproved draft. It does not forcibly abort the model's HTTP request or TTS mid-utterance, or undo an already completed action. An interrupted task may require existing recovery. No new task starts while an earlier task is running.

The implementation has fixture-based tests, including existing bounded research engines and actual local draft writing after approval. A fake browser is used in the new focused browser-route test; physical microphone, real-time interruption latency, GUI appearance and embedded manual-window launch are not independently certified here.

## Change models from this same conversation

Say or type an established local alias such as `q1`, or type "switch model qwen2.5-coder:1.5b". The old model remains selected until the requested Ollama installation is verified. Local-to-local switches retain current bounded chat context. Active model requests, ongoing tasks, and unapproved task cards must finish or be rejected before switching. Task runners are rebuilt for the selected model.

For remote use, type "switch provider nvidia model YOUR_MODEL_ID" (or another supported provider) and review the explicit transfer scope. You must approve the card; the previous chat context is cleared before any new message is sent. API credentials must already exist in your environment. Configuration is validated, but the actual remote connection is checked by the first new inference. Switching back to local also clears the old remote context. Say "current model" to see the current selection.

## Reviewed local coding

- /edit project_folder | relative_source_file | goal: draft with the verified local model; approve the source scope first, then approve the exact diff or type its full SHA256 receipt.
- /scaffold empty_project_folder | {"index.html":"exact source"}: review up to eight exact new source files, then approve the manifest. No overwrites.
- /build project_folder | python-unittest (or npm-test, npm-build): review the exact trusted-project recipe, arguments, config hashes, timeout and receipt. Actual exit status and log tail return in chat. Project scripts may access files or network under the user account; this is not a sandbox.
- Android build recipes require the separate dedicated CLI bootstrap/signing review. No automatic installs, signing, upload or publishing.

## Voice-to-coding workflow and evidence

Say or type 'plan coding in folder "/chosen/project" to fix a specific problem'. A voice request may prepare a read-only project-scope review; only typed approval or the bound review card starts the verified local model. The plan includes a task ID, up to four proposed steps, and a suggested next action. It never executes model-generated commands. Ask for the scoped edit or fixed build recipe next; the journal records exact reviewed receipts and actual read-back/exit observations. For a failed or unverified recorded build, say "repair coding task" and review the new local plan (two repair attempts maximum). An approved source edit is not a functional test; nonzero exit never counts as success. Python test evidence requires a positive observed count; npm recipe evidence is only the reviewed process-exit criterion. Interrupted tasks require workspace reconciliation rather than replay.

"Show coding tasks" lists recent persisted task IDs, phases and repair counts. "Coding status TASK_ID" reads an existing journal after a restart. Raw paths, goals, draft source, logs and profile are not persisted in the journal; after a restart choose scope again before new actions. The in-session active scope is intentionally not reconstructed from hashes. Explicitly approved manual scaffolds and staged manifests create a scoped journal task and read-back observation.

"Generate website in folder \"/chosen/empty/folder\" for a responsive offline page" reviews the fixed three-file manifest scope, then the local model drafts each file in memory. Review all exact file contents and hash before applying. No claim of design quality, functionality or deployment until separately tested.

"/website-qa http://127.0.0.1:8080/ | /chosen/empty/evidence | {\"#title\":\"Example\"}" reviews numeric loopback scope, viewport checks, optional literal text and local screenshot output. This is technical QA only, not real-device or design certification. A stop request does not forcibly interrupt the synchronous Playwright operation; inspect any local files already produced.

"Show schema of database \"/path/to/closed-inventory.sqlite\"" or "/db-select /path/to/closed-inventory.sqlite | {\"table\":\"products\",\"columns\":[\"name\"],\"limit\":10}" shows a read-only snapshot scope review. No raw SQL, live database, model transfer or writes. Results stay in local chat. Avoid snapshots containing sensitive data.

VS Code local review is optional under integrations/vscode: explicit JSON export, exact native diff and manual editor-buffer application. It does not automatically connect to the Companion, run model requests, save, install extensions or publish.
