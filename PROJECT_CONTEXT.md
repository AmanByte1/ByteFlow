# ByteFlow repository context and local coding-plan proposals

Baseline: a514535c3e3ed71654e31fbf58d214c2f85d9a77. Separate review patch. No main/remote changes.

## Design research

- [Aider repository map](https://aider.chat/docs/repomap.html): use concise cross-file declarations and a bounded relevant slice rather than indiscriminately exposing every source file. This implementation uses deterministic lexical relevance on paths and declaration names, not Aider's dependency graph or token ranking implementation.
- [OpenHands SDK design](https://docs.openhands.dev/sdk/arch/design): separate agent core, tool and workspace layers; keep explicit validated state and interchangeable components. This implementation separates repository metadata, local transport, plan schema validation and operator grants. No external SDK code has been copied.

## Usage

```python
from pathlib import Path
from byteflow.project_context import build_repository_map, plan_project
from byteflow.providers.automation_model import AutomationModel

root = Path("path-to-explicitly-selected-project")
repo = build_repository_map(root, "Improve browser loading")
print(repo.prompt_data())

brain = AutomationModel("ollama", "your-installed-model")
plan = plan_project(root, "Improve browser loading", brain,
                    approved_capabilities=("inspect",))
print(plan)
```

The local model adapter verifies the specified installed model through Ollama tags
before structured generation. Cloud-backed, unavailable and remote models are
rejected. Output is a reviewable proposal with up to four inspect,
propose_change, propose_test or review steps, each referring only to an observed
relative file path. A model cannot create permissions. The caller-provided
capability values are metadata only; this layer cannot execute a plan, run shell
commands or write/edit a repository. A trusted permissioned executor is a separate
future integration. No desktop/voice UI changes are included.

## Boundaries

Read-only map: 300 discovered files, 600 entries, 200 entries per directory,
8 levels of traversal, at most 96 KiB per Python source, 2 MiB total source reads,
40 selected files, and 8,000 serialized-character budget. Over-budget directories
are skipped in full instead of selecting nondeterministic filesystem entries.
Only Python declaration names (class/function/method) and allowed source/manifest
filenames are included, not source lines, arguments/defaults, strings, comments,
or manifest contents. Other languages include filenames only. Hidden, sensitive,
dependency/build/cache directories, symlink/junction paths and hardlinked files
are excluded. Invalid/large Python files are represented without symbols.
Sensitive-looking identifiers are filtered, but names should still be reviewed
in unusual repositories that deliberately encode secrets in names. This is not a
sandbox against malicious concurrent mutation of the underlying filesystem.
No network beyond local Ollama, and no persistent plan or secret storage.

## Review verification

`python -m unittest discover -s tests -p test_project_context.py -q`: 12/12
focused tests passed in 0.309s. They verify deterministic relevance and caps,
hidden/sensitive/symlink/hardlink exclusions, no literal or manifest data, schema
sent through existing AutomationModel transport fixture, verified-local-model gate,
malformed/duplicate/arbitrary action and unobserved/path traversal rejection,
remote rejection, and no write or execution even when grants are present.
Actual ByteFlow repository map: 19 selected files, 228 scanned entries, 7,976
serialized characters; truncation correctly indicated.

These are fixture transport tests, not a claim of successful real Ollama model
planning; live installed-model inference requires laptop availability. No full
repository regression claim for this incremental isolated patch.
