'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {makeRequest, makeProposal, parseProposal, reviewProposal, isFresh} = require('../review');

function fixture(text = 'const value = 7;\n', start = 14, end = 15) {
  const request = makeRequest({relativePath: 'src/example.js', text, start, end});
  const proposal = parseProposal(JSON.stringify(makeProposal(request, '9')));
  return {text, request, proposal};
}
test('request contains only selected text, not unrelated file contents', () => {
  const {request} = fixture();
  assert.equal(request.selectedText, '7');
  assert.equal(request.relativePath, 'src/example.js');
  assert.ok(!JSON.stringify(request).includes('const value'));
});
test('valid receipt reconstructs exact diff', () => {
  const {request, proposal, text} = fixture();
  const result = reviewProposal(proposal, text, request.relativePath, request);
  assert.equal(result.before, text);
  assert.equal(result.after, 'const value = 9;\n');
  assert.equal(result.start, 14);
  assert.equal(result.end, 15);
});
test('reject changed text, target, ID and selection', () => {
  const {request, proposal, text} = fixture();
  assert.throws(() => reviewProposal(proposal, text + ' ', request.relativePath, request), /changed/);
  assert.throws(() => reviewProposal(proposal, text, 'wrong.js', request), /changed/);
  assert.throws(() => reviewProposal({...proposal, requestId: 'a'.repeat(36)}, text, request.relativePath, request), /match/);
  assert.throws(() => reviewProposal({...proposal, start: 0}, text, request.relativePath, request), /match/);
});
test('reject path traversal, absolute/UNC paths and extra fields', () => {
  const {proposal} = fixture();
  for (const relativePath of ['../outside.js', '/outside.js', 'C:/outside.js', 'x/../outside.js', 'x\\outside.js', '//outside.js']) {
    assert.throws(() => parseProposal(JSON.stringify({...proposal, relativePath})), /path/);
  }
  assert.throws(() => parseProposal(JSON.stringify({...proposal, command: 'run'})), /fields/);
});
test('reject invalid JSON, too large, bad hash, nontext', () => {
  const {proposal} = fixture();
  assert.throws(() => parseProposal('{'));
  assert.throws(() => parseProposal('x'.repeat(2 * 1024 * 1024 + 1)), /limit/);
  assert.throws(() => parseProposal(JSON.stringify({...proposal, baseSha256: 'z'})), /proposal/);
  assert.throws(() => parseProposal(JSON.stringify({...proposal, replacementText: 1})), /text/);
});
test('selection offsets support Unicode and prevent splitting surrogate pairs', () => {
  const text = 'A🙂B';
  assert.throws(() => makeRequest({relativePath: 'x.js', text, start: 1, end: 2}), /splits/);
  const request = makeRequest({relativePath: 'x.js', text, start: 1, end: 3});
  const proposal = parseProposal(JSON.stringify(makeProposal(request, 'C')));
  assert.equal(reviewProposal(proposal, text, request.relativePath, request).after, 'ACB');
  assert.throws(() => makeProposal(request, '\uD800'), /Unicode/);
});
test('exact diff normalizes CRLF, empty document EOL, rejects mixed EOL', () => {
  for (const [text, expected] of [['a\r\nb', 'x\r\ny'], ['', 'x\r\ny']]) {
    const request = makeRequest({relativePath: 'x.js', text, start: 0, end: text.length});
    const proposal = parseProposal(JSON.stringify(makeProposal(request, 'x\ny')));
    assert.equal(reviewProposal(proposal, text, request.relativePath, request, '\r\n').after, expected);
  }
  const text = 'a\r\nb\nc';
  const request = makeRequest({relativePath: 'x.js', text, start: 0, end: text.length});
  assert.throws(() => reviewProposal(makeProposal(request, 'x'), text, request.relativePath, request), /Mixed/);
});
test('reject no changes, allow deletion', () => {
  const {request, text} = fixture();
  assert.throws(() => reviewProposal(makeProposal(request, '7'), text, request.relativePath, request), /no changes/);
  assert.equal(reviewProposal(makeProposal(request, ''), text, request.relativePath, request).after, 'const value = ;\n');
});
test('stale document identity, version, text and closed checks', () => {
  const {request, text} = fixture();
  const snapshot = {uri: 'file:///src/example.js', version: 5, baseSha256: request.baseSha256};
  const state = {...snapshot, text, documentOpen: true};
  assert.equal(isFresh(snapshot, state), true);
  for (const patch of [{uri: 'file:///other.js'}, {version: 6}, {text: text + ' '}, {documentOpen: false}]) {
    assert.equal(isFresh(snapshot, {...state, ...patch}), false);
  }
});
test('manifest commands, trust and local-only constraints', () => {
  const manifest = require('../package.json');
  assert.equal(manifest.main, './extension.js');
  assert.equal(manifest.capabilities.untrustedWorkspaces.supported, false);
  assert.equal(manifest.capabilities.virtualWorkspaces.supported, false);
  assert.equal(manifest.contributes.commands.length, 4);
  assert.ok(manifest.contributes.commands.every(cmd => manifest.activationEvents.includes('onCommand:' + cmd.command)));
  assert.deepEqual(manifest.extensionKind, ['workspace']);
});
