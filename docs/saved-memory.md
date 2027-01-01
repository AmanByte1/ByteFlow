# User-controlled saved memory (foundation)

ByteFlow already has bounded conversation history in `byteflow.memory.Memory`,
including optional JSON persistence and TF-IDF search. Saved preferences and
project facts serve a different purpose: the user can explicitly keep,
inspect, edit, forget, or reset selected facts without collecting all chat
content. The new store uses Python's bundled SQLite and makes no network calls.

```python
from byteflow.saved_memory import SavedMemoryStore

memory = SavedMemoryStore("private/byteflow-preferences.db")
record = memory.save(kind="preference", scope="global",
                     key="language", value="Hinglish")
memory.save(kind="project_fact", scope="ByteFlow",
            key="model", value="Ollama")
print(memory.list(scope="ByteFlow"))
memory.delete(record.id)
memory.reset(scope="ByteFlow")
```

- `save` updates the same (kind, scope, key) entry; capacity is limited to
  500 entries (or a lower configured limit), with 2,000 characters per value.
  It never silently evicts a fact; full storage requires explicit deletion.
- `list` can filter exact scopes and kinds; `delete` removes a selected ID;
  `reset` removes one scope or all saved facts, not chat history.
- SQLite uses transactions to prevent concurrent writes crossing the limit.
  Newly created files use restrictive POSIX permissions. Windows users should
  choose their own protected application-data folder. Data is not encrypted;
  deletion is logical and cannot guarantee secure erasure of backups or disks.
- This is a local API, not a Companion screen or a memory tool available to
  models. The trusted app must enforce explicit user consent for mutations.
  No integration inserts saved memory into a prompt, sends it to any model
  provider, or copies it to a connector. A future controller must ask for
  explicit review before exporting selected values to remote models.
  Never store passwords, API tokens, medical or other secrets here.

## Read-only connector capability boundary

`byteflow.connectors.capabilities()` lists a typed, read-only public GitHub
repository metadata connector. It accepts an explicitly selected owner and
repository and an explicit authorization supplied by a trusted controller.
It uses an unauthenticated HTTPS GET on the fixed GitHub API host. It does
not collect or accept tokens, read private repositories or write anywhere;
redirects and oversized/unexpected results are rejected. The typed evidence
contains only the repository name, default branch, archived flag, and source
URLs. It does not pass arbitrary descriptions or instructions to a model.

```python
from byteflow.connectors import public_repository_evidence

# Only call after obtaining the user's approval for the selected repository.
evidence = public_repository_evidence(
    owner="example-org", repository="example-repo", authorized=True
)
```

This is an independent API, not a live Gmail/Calendar integration, UI or tool
dispatcher. Tests exercise deterministic simulated GitHub responses; no
actual user repository or credentials were accessed.
