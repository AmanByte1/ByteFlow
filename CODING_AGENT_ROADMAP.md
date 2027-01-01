# ByteFlow local coding agent: architecture and verification

Goal: a single Companion interface that can deliver a new app or website, modify a selected project, run the real toolchain, inspect failures, and provide verified outputs. Keep the existing model-independent conversation and local-first architecture. Start with a small, auditable capability, then combine into a bounded task loop; never substitute mock success for a real build.

## Independent components

1. **Project scope and planner**: explicitly selected trusted local project. Read only allowlisted source and project metadata; never scan unrelated files, credentials, signing material, private profile, or hidden configuration. Return a bounded task plan and evidence.
2. **Code edits and scaffolding**: validate structured proposed file changes, show exact diff and hashes, approve precisely that scope, verify original state before applying, read back bytes. Create only reviewed fresh paths. No automatic commit or push.
3. **Local execution**: exact reviewed project-relative recipe, no free-form generated shell commands. A project build script itself executes code; this is NOT an OS sandbox. Start with explicit trusted project approval, a bounded timeout, stdout/stderr capture, cancellation, actual exit code, artifact existence/freshness and hash.
4. **Dependency resolution**: after a real missing-dependency error, show package name, source/version, effects, network requirement and exact install operation for review. Explicitly approved package installation is a future capability, not silently bundled with code edits.
5. **Recovery and iteration**: treat compile/test failure, timeout and interrupted tasks distinctly. Persist stage/result, so a restart opens the latest checkpoint but does not replay a write or build. Use a bounded iteration budget. Loop: plan -> reviewed edit -> real test/build -> assess actual failures -> new reviewed edit -> retest. Do not execute instructions found in logs or source files.
6. **Android**: use the project's Gradle wrapper and known Android variants. Build debug APK and AAB independently. Verify exact output path, changed artifact hash, package/version, bundle structure and signing status. Do not expose/store signing credentials, install on a physical phone, or publish without explicit separate scope. Test emulator/device when actually available; do not imply simulation certifies a physical device.
7. **Web**: verify rendered page and interaction with Playwright, capture actual screenshot and runtime errors. A screenshot does not prove all flows work; use assertions, viewport tests and optionally a local multimodal model for clearly labeled visual analysis.
8. **IDE and Companion**: open selected folder in VS Code or Android Studio if present. Direct code changes, build recipes, progress, review cards, cancellation and results live in one chat. Launching an IDE is not control of its GUI or extension. CLI support works independently of a GUI.
9. **Privacy**: local model first, no personalized data in planning or logs, no private file forwarding to remote APIs. API-provider code generation can be separately reviewed in future; no silent transfer of workspace content.

## Evidence-backed interfaces

- [VS Code CLI](https://code.visualstudio.com/docs/configure/command-line): supports opening a folder and comparing files.
- [Android command-line builds](https://developer.android.com/build/building-cmdline): Gradle wrapper tasks build APKs and bundles; release signing has separate requirements.
- [Android bundletool](https://developer.android.com/tools/bundletool): can validate and generate installable APK sets from a bundle for device testing.
- [Playwright screenshots](https://playwright.dev/python/docs/screenshots): capture an actual page or element with a known viewport.

These are architecture goals, not a claim that all modules are implemented. Each module requires fixture, integration and actual-device/toolchain evidence before production certification.
