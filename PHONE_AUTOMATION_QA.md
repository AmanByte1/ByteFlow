# Phone and legacy automation audit

Baseline: AmanByte1/ByteFlow main `a514535c3e3ed71654e31fbf58d214c2f85d9a77`.
Review-only patch. Do not publish the old LAN UI to the internet; the existing optional LAN authentication is plain HTTP, not encrypted. Default standalone frontend now binds loopback; explicit `--host 0.0.0.0` is required for trusted-LAN use.

## Verified bugs and changes
- Actual UI polled /status and posted /chat, but frontend routes had /api prefixes only. Added backward-compatible aliases for phone status, chat, and automation. HTTP proxies now preserve status for chat/automation failures.
- Unrecognized legacy task returned “Error” wrapped in ok:true. Unknown tasks now return 404; recognized task failures from legacy return strings are reported as 422.
- Natural-language legacy automation could run arbitrary model-selected tasks (including shell and file ops), then fall back to a general agent. It now exposes only explicit read-only task names, validates plan shape and blocks everything else. Existing named direct task API remains an explicit local/authorized operator surface, not a safe autonomous interface. Do not expose this legacy surface beyond private trusted networks. General legacy chat/run, terminal, scheduled shell commands, integrations, plugins and file routes still need further permission review.
- Chat response had inline JavaScript construction with untrusted model text, concurrent-send duplication, offline status overwritten as online; now response text is literal, copy is a DOM listener, one send at a time, and error stays visible. Browser tab index corrected. Mobile zoom restored.

## Validation
- Three focused tests: authenticated LAN simulation, cross-origin rejection, local-only Browser Lab, proxy HTTP status, real file read, missing/unknown task, mock planner rejects shell/environment/confirmation operations and no fallback.
- Actual headless Chromium 390x844 and 320x640, touch input, Basic authentication, two real loopback HTTP servers, real core automator reading a synthetic fixture; chatbot uses a mocked response, not an inference claim. No external sites or physical phone were accessed, and no commands, external sends, or device configuration changes were performed.
- Current mobile UI remains an older tabbed interface; next integration should route its primary chat to the companion conversation/task engine and move legacy capabilities into optional panels, with safe reviewed approvals. Phone browser responsiveness is not proof of real Wi-Fi or microphone/headset operation. Real phone and live model checks are pending.
- Full exact-baseline regression: 343 passed, 2 skipped, 38 subtests passed (14.80 seconds).
