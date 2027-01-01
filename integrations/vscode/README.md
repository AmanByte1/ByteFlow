# ByteFlow Local Review for VS Code

Optional front end for the existing ByteFlow coding assistant: not a new IDE,
model, or autonomous agent. No server or network connection. Its bridge is
explicit local JSON files for locally reviewed code proposals.

## Review workflow

1. Open a trusted local workspace and regular source file in desktop VS Code.
   Select the code for review (or leave the cursor without a selection to
   request the whole file).
2. Command Palette → **ByteFlow: Export Local Review Request**. Approve export
   to a new private local JSON file outside Git and synced directories.
3. Use a local ByteFlow workflow to review the chosen request and produce
   replacement text. This prototype does not automatically call the ByteFlow
   Companion, pass source to a model or collect profile data. Do not submit the
   request to remote services. Save only the replacement for the selected
   text, not a Markdown code fence or explanation.
4. Build the matching receipt using the local utility:

   ```sh
   node make-proposal.js request.json replacement.txt proposal.json
   ```

   A future trusted local ByteFlow adapter can emit the same format directly.
5. Command Palette → **ByteFlow: Review Local Edit Proposal**, select the
   proposal. The native diff displays exact frozen before/after snapshots
   without editing the source. A proposal must match the current exported
   request in memory; do not close/reload VS Code during review.
6. After inspecting the diff, run **ByteFlow: Apply Reviewed Proposal** and
   approve its modal confirmation. It changes one selected range in the
   editor buffer with an undo stop; it does not save, run, commit or publish.
   Save manually. **ByteFlow: Discard Reviewed Proposal** cancels the request.

## Integration contract

Request schema `byteflow.review-request.v1`:

- `requestId`: generated UUID (match exactly).
- `relativePath`: normalized relative path with slash separators.
- `baseSha256`: lowercase SHA-256 of the whole editor buffer as UTF-8 text.
- `start`, `end`: UTF-16 code-unit offsets (VS Code and JavaScript convention).
- `selectedText`: selected source only.

Proposal schema `byteflow.edit-proposal.v1`: copy the first five fields
(`requestId`, `relativePath`, `baseSha256`, `start`, `end`) verbatim, replace
`selectedText` with `replacementText` and change `schema`. Unknown fields
are rejected. Do not recalculate offsets. The backend should generate
replacement only for selectedText. The utility does not generate code itself.

## Safety/privacy

- No dependencies, network requests, profile access, telemetry, webview,
  command execution or automatic model prompt. Unsupported in untrusted,
  virtual or remote workspaces.
- One regular local workspace file, one in-memory request, max source 256 KiB,
  max receipt 2 MiB. No traversal, unrelated files, multi-file edits or
  symbolic-link escape.
- Receipt matching is not approval. Import, inspect exact diff, then apply
  through separate command and modal. Changed document version, content,
  target or selection prevents stale application.
- Exported source/receipt files are plaintext: keep them in private local
  locations and delete when done. VS Code itself may retain undo/history;
  this extension does not control other extensions or editor history.
- A future Companion adapter may use the request format with a verified local
  model and produce the receipt. Do not expose an unauthenticated HTTP
  endpoint. This prototype has no automatically connected model/backend.

## Test and package

```sh
npm run check
npm test
```

Tests cover pure receipt validation, actual local JSON files, and **simulated**
editor commands. They do not run the real VS Code Extension Host. To exercise
the real host, use the Extension Development Host with this directory as
`extensionDevelopmentPath` and a disposable workspace; verify review,
denial, application, Undo, changed-buffer rejection and untrusted mode.

Package locally with the official `@vscode/vsce` tool:

```sh
npx --yes @vscode/vsce package --no-dependencies
```

Installation and Marketplace publication are not performed.

Official references: [Extension API](https://code.visualstudio.com/api),
[Workspace Trust](https://code.visualstudio.com/api/extension-guides/workspace-trust),
[Virtual Documents](https://code.visualstudio.com/api/extension-guides/virtual-documents),
[Built-in Commands](https://code.visualstudio.com/api/references/commands),
[Packaging](https://code.visualstudio.com/api/working-with-extensions/publishing-extension).
