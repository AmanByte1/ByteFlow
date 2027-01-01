'use strict';
const vscode = require('vscode');
const fs = require('node:fs/promises');
const {constants} = require('node:fs');
const path = require('node:path');
const {randomUUID} = require('node:crypto');
const {makeRequest, parseProposal, reviewProposal, isFresh, MAX_RECEIPT} = require('./review');

function checkTrust() {
  if (!vscode.workspace.isTrusted || vscode.env.remoteName) {
    throw new Error('ByteFlow requires a trusted local desktop workspace.');
  }
}

async function localTarget(document) {
  checkTrust();
  if (!document || document.isClosed || document.uri.scheme !== 'file' || document.isUntitled) {
    throw new Error('Open an existing local source file first.');
  }
  const folder = vscode.workspace.getWorkspaceFolder(document.uri);
  if (!folder || folder.uri.scheme !== 'file') throw new Error('File must belong to an open local workspace.');
  const root = await fs.realpath(folder.uri.fsPath);
  const actual = await fs.realpath(document.uri.fsPath);
  const info = await fs.stat(actual);
  const relative = path.relative(root, actual);
  if (!info.isFile() || !relative || relative === '..' || relative.startsWith('..' + path.sep) ||
      path.isAbsolute(relative) || relative !== path.relative(folder.uri.fsPath, document.uri.fsPath)) {
    throw new Error('File must be a regular, non-symlinked workspace file.');
  }
  return {root, actual, relativePath: relative.split(path.sep).join('/')};
}

async function readReceipt(uri) {
  if (uri.scheme !== 'file') throw new Error('Select a local JSON receipt.');
  const item = await fs.lstat(uri.fsPath);
  if (!item.isFile() || item.isSymbolicLink() || item.size > MAX_RECEIPT) throw new Error('Invalid receipt file.');
  const handle = await fs.open(uri.fsPath, constants.O_RDONLY | (constants.O_NOFOLLOW || 0));
  try {
    if (!(await handle.stat()).isFile()) throw new Error('Invalid receipt file.');
    // Read a bounded amount even if the file is concurrently enlarged.
    const buffer = Buffer.alloc(MAX_RECEIPT + 1);
    let offset = 0;
    while (offset < buffer.length) {
      const {bytesRead} = await handle.read(buffer, offset, buffer.length - offset, offset);
      if (!bytesRead) break;
      offset += bytesRead;
    }
    if (offset > MAX_RECEIPT) throw new Error('Receipt exceeds size limit.');
    return new TextDecoder('utf-8', {fatal: true}).decode(buffer.subarray(0, offset));
  } finally { await handle.close(); }
}

function activate(context) {
  let requestState;
  let pending;
  let busy = false;
  const virtual = new Map();

  function discard() {
    requestState = undefined;
    pending = undefined;
    virtual.clear();
  }
  async function run(action) {
    if (busy) {
      vscode.window.showWarningMessage('A ByteFlow review command is already running.');
      return;
    }
    busy = true;
    try { checkTrust(); await action(); }
    catch (error) {
      // Never echo source or raw receipt contents to UI/logs.
      const message = error && typeof error.message === 'string' ? error.message : 'Review command failed.';
      vscode.window.showErrorMessage('ByteFlow: ' + message.slice(0, 200));
    } finally { busy = false; }
  }

  const registrations = [
    vscode.workspace.registerTextDocumentContentProvider('byteflow-review', {
      provideTextDocumentContent(uri) { return virtual.get(uri.toString()) || ''; }
    }),
    vscode.commands.registerCommand('byteflow.exportReviewRequest', () => run(async () => {
      const editor = vscode.window.activeTextEditor;
      const document = editor?.document;
      const target = await localTarget(document);
      const selection = editor.selection;
      if (editor.selections.length !== 1) throw new Error('Use one selection or place the cursor to select the entire file.');
      const text = document.getText();
      const version = document.version;
      const start = selection.isEmpty ? 0 : document.offsetAt(selection.start);
      const end = selection.isEmpty ? text.length : document.offsetAt(selection.end);
      const request = makeRequest({relativePath: target.relativePath, text, start, end});
      const confirmed = await vscode.window.showWarningMessage(
        'Export the selected source as a local JSON file? Keep it private, outside Git and cloud-synced folders.',
        {modal: true}, 'Export Local Request'
      );
      if (confirmed !== 'Export Local Request') return;
      const destination = await vscode.window.showSaveDialog({
        filters: {'JSON file': ['json']}, saveLabel: 'Export Local ByteFlow Request'
      });
      if (!destination) return;
      checkTrust();
      if (document.isClosed || document.version !== version || document.getText() !== text) {
        throw new Error('Editor changed. Export a fresh review request.');
      }
      if (destination.scheme !== 'file') throw new Error('Choose a local file.');
      // No overwriting existing files and no automatic transfer to backend.
      await fs.writeFile(destination.fsPath, JSON.stringify(request, null, 2), {flag: 'wx', mode: 0o600});
      discard();
      requestState = {request, document, target, version};
      vscode.window.showInformationMessage('Local review request exported. Create a matching ByteFlow proposal, then run Review Local Edit Proposal.');
    })),
    vscode.commands.registerCommand('byteflow.reviewProposal', () => run(async () => {
      if (!requestState) throw new Error('Export a local review request first.');
      const {request, document, target, version} = requestState;
      const uri = document.uri.toString();
      const chosen = await vscode.window.showOpenDialog({
        canSelectFiles: true, canSelectFolders: false, canSelectMany: false,
        filters: {'JSON file': ['json']}, openLabel: 'Review ByteFlow Proposal'
      });
      if (!chosen?.length) return;
      const proposal = parseProposal(await readReceipt(chosen[0]));
      const currentTarget = await localTarget(document);
      const text = document.getText();
      if (currentTarget.actual !== target.actual ||
          !isFresh({uri, version, baseSha256: request.baseSha256},
                   {uri, version: document.version, text, documentOpen: !document.isClosed})) {
        throw new Error('Editor changed. Export a fresh review request.');
      }
      const diff = reviewProposal(proposal, text, target.relativePath, request, document.eol === vscode.EndOfLine.CRLF ? '\r\n' : '\n');
      // Two read-only immutable snapshots: exact original and proposed text.
      // Do not compare a changing live document to an old proposed snapshot.
      const old = vscode.Uri.parse('byteflow-review:/before/' + randomUUID() + '/' + encodeURIComponent(path.basename(target.actual)));
      const next = vscode.Uri.parse('byteflow-review:/after/' + randomUUID() + '/' + encodeURIComponent(path.basename(target.actual)));
      pending = undefined;
      virtual.clear();
      virtual.set(old.toString(), diff.before);
      virtual.set(next.toString(), diff.after);
      await vscode.commands.executeCommand('vscode.diff', old, next, 'ByteFlow Review: ' + target.relativePath);
      pending = {document, target, uri, version, baseSha256: request.baseSha256, diff};
      vscode.window.showInformationMessage('Inspect the diff. Run Apply Reviewed Proposal only if you approve it.');
    })),
    vscode.commands.registerCommand('byteflow.applyReviewedProposal', () => run(async () => {
      if (!pending) throw new Error('Review a local proposal first.');
      const selected = pending;
      const {document, target, diff} = selected;
      function requireFresh() {
        checkTrust();
        if (!isFresh(selected, {uri: document.uri.toString(), version: document.version,
            text: document.getText(), documentOpen: !document.isClosed})) {
          discard();
          throw new Error('The editor changed after review. Export and review a new proposal.');
        }
      }
      requireFresh();
      const approval = await vscode.window.showWarningMessage(
        'Apply this reviewed change to ' + target.relativePath + '? It will edit the buffer but will not save, run, commit or publish it.',
        {modal: true}, 'Apply Reviewed Change'
      );
      if (approval !== 'Apply Reviewed Change') return;
      requireFresh();
      const currentTarget = await localTarget(document);
      if (currentTarget.actual !== target.actual) throw new Error('Target file changed.');
      const editor = await vscode.window.showTextDocument(document, {preview: false});
      requireFresh();
      // TextEditor.edit rejects stale document versions in VS Code. No awaits
      // between the last freshness check and constructing the single edit.
      const range = new vscode.Range(document.positionAt(diff.start), document.positionAt(diff.end));
      const success = await editor.edit(builder => builder.replace(range, diff.replacement),
        {undoStopBefore: true, undoStopAfter: true});
      discard();
      if (!success) throw new Error('VS Code rejected the edit. No successful apply was reported.');
      if (document.getText() !== diff.after) {
        throw new Error('Editor differs from the reviewed preview, inspect before saving or use Undo.');
      }
      vscode.window.showInformationMessage('Reviewed change applied to the editor buffer. Save manually when ready.');
    })),
    vscode.commands.registerCommand('byteflow.discardProposal', () => run(async () => {
      discard();
      vscode.window.showInformationMessage('ByteFlow review discarded.');
    })),
    {dispose: discard}
  ];
  context.subscriptions.push(...registrations);
}

module.exports = {activate};
