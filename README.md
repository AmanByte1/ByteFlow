# ByteFlow v2.0

An AI-powered desktop assistant you control from your phone.
ByteFlow runs on your laptop — your phone is just the remote.

---

## Quick Start (Windows)

**Option A — PowerShell (recommended):**
```powershell
.\START.ps1
```

**Option B — Batch file:**
```bat
START.bat
```

**Option C — Manual (2 terminals):**
```bash
# Terminal 1
python -m byteflow.api_server --model llama3

# Terminal 2
python -m byteflow_frontend
```

Then scan the QR code or open the URL shown on your phone.

---

## Requirements

- Python 3.10+
- Ollama — ollama.com — with at least one model

```bash
ollama pull llama3
```

```bash
pip install fastapi "uvicorn[standard]" httpx pydantic qrcode psutil pyperclip
```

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
| Core offline | python -m byteflow.api_server |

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
# or start the phone UI and its local core:
python -m byteflow_frontend --with-core --provider nvidia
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
