# ByteFlow v2.0

An AI-powered desktop assistant you control from your phone.
ByteFlow runs on your laptop — your phone is just the remote.

---

## Start here (Python 3.10+)

If you are using a local model, install [Ollama](https://ollama.com/download),
then clone/open this repository and run:

```bash
python -m pip install -e ".[ollama,server]"
ollama pull llama3
byteflow doctor --ui
byteflow start
```

If Ollama is not running, start it with `ollama serve` in a separate terminal.
Open the local URL that ByteFlow prints. No model download happens automatically.
`byteflow doctor` checks the local client, server and exact requested model
using the [local model-list endpoint](https://docs.ollama.com/api/tags), without
sending an inference prompt. For a lighter model already installed, use
`byteflow doctor --model q1` and `byteflow start --model q1`.

**Want only the terminal?** Install `.[ollama]` instead, then run:

```bash
byteflow chat "Explain recursion"
byteflow run "add 10 and 20"
byteflow memory --n 5
```

**Want to use your phone?** Run `byteflow start --lan` instead on trusted private
Wi-Fi. Scan the QR code and use the generated login shown on the laptop.
The default `byteflow start` is laptop-only. Press Ctrl+C to stop the web
interface and the core it started.

Useful commands: `byteflow --help`, `byteflow --version`,
`byteflow doctor --json`, `byteflow start --help`.

Code mode can execute generated code on local Ollama; use
`byteflow code "your request" --no-execute` to review code without running it.
The subprocess runner is not a full security sandbox. Avoid unknown
extensions or untrusted prompts when automation/desktop tools are enabled.

Advanced Windows launch scripts and manual two-terminal startup remain
available for existing users. Prefer the commands above for normal setup:

```bash
python -m byteflow.api_server --model llama3
python -m byteflow_frontend
```

Do not install the large experimental `requirements.txt` stack for the basic
CLI or web interface; the extras in `pyproject.toml` keep these modes smaller.

---

## Phone UI — 7 Tabs

| Tab | What it does |
|-----|-------------|
| 💬 Chat | Talk to ByteFlow — Auto, Chat, Code, Search modes |
| 🎙️ Voice | Tap the orb, speak, hear the response |
| 📁 Files | Browse and read files on your laptop |
| 🧑‍💻 Code | Write, fix, review, run code in any language |
| ⏰ Tasks | Schedule shell commands |
| 🧩 Plugins | Browse and install plugins |
| 📡 Devices | See all connected devices |

---

## Using Different Models

```bash
python -m byteflow.api_server --model llama3
python -m byteflow.api_server --model my-buddy
python -m byteflow.api_server --model mistral
```

---

## Troubleshooting

| Problem | Fix |
|---------|-----|
| model not found | ollama pull llama3 |
| Phone can't connect | Same WiFi? Use IP shown in terminal |
| Connection refused | Run ollama serve first |
| Core offline | byteflow doctor --ui, then byteflow start |

## Optional NVIDIA API (local-first remains default)

ByteFlow now supports the NVIDIA-hosted OpenAI-compatible chat-completions
API at `https://integrate.api.nvidia.com/v1/chat/completions`.
Choose an available chat model ID from your NVIDIA Build account; no specific
model or free quota is assumed. The NVIDIA provider is opt-in; setting a key
alone does not switch from Ollama.

In PowerShell, set your existing key without storing it in this repository:

```powershell
$env:NVIDIA_API_KEY = Read-Host "Existing NVIDIA API key" -MaskInput
$env:NVIDIA_MODEL = Read-Host "NVIDIA chat model ID"
byteflow chat "Explain Python decorators" --provider nvidia
# Check configuration (does not contact NVIDIA), then start the laptop UI:
byteflow doctor --provider nvidia --ui
byteflow start --provider nvidia
# Add --lan only for a phone on trusted private Wi-Fi.
```

On Linux/macOS, use a hidden prompt, e.g. `read -rs NVIDIA_API_KEY; export NVIDIA_API_KEY`
and `export NVIDIA_MODEL='your/model-id'`. Keep the key private and unset it
after use. Never paste it into chat, git, screenshots or browser storage.
A specific model can also be selected with `--model`. No key generation,
paid request or live NVIDIA inference was performed in the tests. See
[NVIDIA official endpoint documentation](https://docs.nvidia.com/nemo/microservices/26.3.1/troubleshooting/guardrails.html).

NVIDIA inference sends the prompt and any in-session conversation context to a
remote service. It uses ephemeral memory and does not auto-load the local
knowledge base or profile. Remote `run` behaves as plain chat, desktop
extensions and code execution are disabled for cloud inference, and
knowledge-base chat and natural-language automation require local Ollama.
Do not send sensitive material to a remote service. Use Ollama for offline
agentic tools and normal persistent local memory.

Install the appropriate optional extras:

```bash
pip install -e ".[ollama,server,dev]"
# NVIDIA alone does not require the Ollama Python package:
pip install -e ".[server,dev]"
```

### Local HTTP safety

The core now listens only on loopback (127.0.0.1). The phone frontend remains
LAN-capable: when started on a non-loopback address it generates a random
passphrase and prints it in the local terminal. Use username `byteflow` and
that passphrase when the phone browser asks. Alternatively supply a strong
`BYTEFLOW_ACCESS_TOKEN` via a local environment variable before starting the
frontend. The browser is not given any NVIDIA credentials.
The LAN login is plain HTTP Basic authentication; use a trusted private
network only, never port-forward it or expose it to the internet. Use
`python -m byteflow_frontend --host 127.0.0.1` for laptop-only access.
The existing unrestricted desktop/terminal capabilities remain intended
only for the owner; this is not a multi-user production security boundary.

### Review regression

`python -m pytest tests -q` runs the full suite when pytest is installed.
`python -m unittest discover -s tests -p test_review_hardening.py` runs the
new provider, CLI, HTTP and permission tests offline.

## Browser Lab (optional)

Use local Chromium with step-by-step approval: install `python -m pip install -e ".[ollama,server,browser]"`, run `python -m playwright install chromium`, then `byteflow start --browser --open`. The Browser page provides live screenshots, manual page controls, and local Ollama action suggestions. CLI: `byteflow browse https://example.com --goal "Summarize the page"`. See [Browser Lab guide](BROWSER_LAB.md).
