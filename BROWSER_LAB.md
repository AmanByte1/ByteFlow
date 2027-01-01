# ByteFlow Browser Lab

An optional, local-first browser control surface inspired by the structured
element-reference workflow in [Playwright MCP](https://github.com/microsoft/playwright-mcp).

## Why this architecture?

- [Playwright Python](https://playwright.dev/python/docs/intro) provides supported
  Chromium, Firefox and WebKit automation, locators, screenshots, and isolated
  [browser contexts](https://playwright.dev/python/docs/browser-contexts).
  We use its native Chromium driver directly: no second agent framework and
  no hosted browser subscription.
- [Browser Use](https://github.com/browser-use/browser-use) offers a higher-level
  Python browser-agent loop; ByteFlow already has a local LLM provider, so
  importing another planner would duplicate dependencies and decisions.
- [Selenium](https://www.selenium.dev/documentation/) is mature and broadly
  compatible through WebDriver, particularly for test grids. Playwright's
  integrated context isolation and DOM locators better match this local lab.

This is a separate feature, not a browser replacement or an unrestricted
autonomous web agent. No third-party browser agent code is copied.

## Install and launch

From the ByteFlow checkout:

```console
python -m pip install -e ".[ollama,server,browser]"
python -m playwright install chromium
byteflow start --browser --open
```

Open **Browser** in the ByteFlow navigation, or http://localhost:7860/browser.
Pick bundled Chromium, or your installed Chrome/Edge. On Windows, if the
Playwright download is unavailable, select the installed Chrome or Edge channel
instead. Chrome/Edge are not required if bundled Chromium is installed.

**Terminal mode**, with the same controls and approval prompts:

```console
byteflow browse https://example.com
byteflow browse https://example.com --goal "Read the headline and summarize it"
byteflow browse https://example.com --channel chrome
byteflow browse https://example.com --headless --allow-origin https://cdn.example.com
```

## How the AI-assisted loop works

1. Open a website in a fresh local Chromium context.
2. Inspect the real page screenshot, visible text, and reachable controls.
3. Type a goal and select **Propose next step**. Your installed local Ollama
   model receives the bounded visible page snapshot and returns one JSON action.
4. Inspect the action, reference and input. **Approve & execute** applies that
   exact step. Cancel does not act. Repeat as needed.
5. Close the session to discard its browser state. The UI's normal chat does
   not control the browser or store browser data in ByteFlow memory.

Manual navigation, back, refresh, scroll, click, fill, select, and screenshot
work without an AI suggestion. A visible browser permits manual login;
the controller intentionally does not automate sensitive fields, upload files,
CAPTCHAs, or payment details. All actions may still have real effects on the
website: review submit buttons carefully.

## Boundaries

- Disabled by default. `--browser` enables it only for local Ollama/loopback,
  not LAN or NVIDIA. The existing frontend and core host/origin checks remain.
- No existing browser profile, cookies, local storage export, arbitrary JS,
  shell, browser extensions, file uploads, or automated downloads.
- User supplies the initial URL and up to seven additional exact origins.
  Requests to unauthorized origins are blocked by routing, and an observed
  out-of-scope top-level navigation closes the session. This is an application
  guard, not a hardened network sandbox: websites may redirect or execute their
  own code, and real local/enterprise sites may need additional origin setup.
- Controls are snapshot-scoped. Stale or changed targets fail rather than
  resolving a guessed selector. Browser actions require explicit approval.
- The planner is limited to local Ollama and page text is treated as
  untrusted. Do not rely on a model to identify unsafe content. Review each
  action and manually handle login, challenge, and consequential submissions.

## Tests

```console
python -m pip install -e ".[dev,server,browser]"
python -m pytest tests -q
BYTEFLOW_BROWSER_E2E=1 python -m pytest tests/test_browser_control.py -q
```

On PowerShell: `$env:BYTEFLOW_BROWSER_E2E="1"`. The E2E test starts a local HTTP
fixture, opens an isolated Chromium instance, fills and clicks a test form,
checks the changed page, and captures a PNG. Optionally choose
`BYTEFLOW_BROWSER_CHANNEL=chrome` or `msedge` to test installed browsers.

Browser tasks can now persist across restarts. See [Task Agent](TASK_AGENT.md) for the local, opt-in multi-step workflow.
