# Local project generation review

The operator supplies a short explicit project brief and explicitly selects an existing empty project folder. The default source manifest is index.html, styles.css, and app.js. Other supported static text files may be selected explicitly (6 maximum). The model never selects filesystem paths. The helper consumes only the brief and scoped proposal content; it does not read conversation history, credentials, profile or unrelated files.

```python
from byteflow.providers.automation_model import AutomationModel
from byteflow.project_generation import ProjectGenerator
from byteflow.project_scaffold import NewProject

scope = NewProject("/path/to/existing-empty-folder")
generator = ProjectGenerator(AutomationModel(model="qwen2.5-coder:7b"))
review = generator.propose(scope, "A responsive offline task tracker with add/filter/complete controls")
# Present review.files and review.approval_sha256 for explicit operator review.
# Only after the operator approves that exact hash:
# scope.apply(review, operator_approved_sha256)
```

The generator uses the verified local model selection and no-proxy/no-redirect transport in AutomationModel. Ollama native structured output is documented at https://docs.ollama.com/capabilities/structured-outputs. Per-file strict schema and JSON keys are validated locally, 4096-token generation cap, and a complete stop reason is required. The exact manifest is handled by NewProject's existing scope checks. Malformed or truncated output yields no review and no write. Sensitive-text guard and basic web-source forbidden pattern checks are additional safeguards, not a complete secret detector or JavaScript sandbox. Model-produced source is untrusted, must be presented for approval, and must not be run outside the separately authorized network-isolated project runner.

Before applying, produce a fresh proposal if an operator requests a fix:
```python
repaired = generator.repair(scope, review,
    "A responsive offline task tracker with add/filter/complete controls",
    "At 320px the cards overlap; fix CSS without changing the file manifest",
    selected_paths=["styles.css"])
# Review and approve the new exact hash, not the prior hash.
```
A repair can change up to three selected manifest files per call. After the folder has been created, use the separate code-review/edit approval workflow for an existing project; this scaffold helper intentionally rejects nonempty folders.

This is staged model-driven source generation, not an autonomous website deployment or test runner. A successful proposal does not certify appearance, functionality, security, browser execution, responsive layout, or a real model's quality. Actual browser testing, frontend QA, and code-level iteration remain separate scoped actions. No automatic external network requests, commands or deployment occur.
