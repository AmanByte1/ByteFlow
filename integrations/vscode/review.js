'use strict';
// Pure receipt validation. No filesystem, network, model or editor effects.
const {createHash, randomUUID} = require('node:crypto');
const MAX_TEXT = 256 * 1024;
const MAX_RECEIPT = 2 * 1024 * 1024;
const HASH = /^[a-f0-9]{64}$/;
const ID = /^[a-f0-9-]{36}$/i;

function hash(text) {
  return createHash('sha256').update(text, 'utf8').digest('hex');
}

function assertText(text, label) {
  if (typeof text !== 'string' || Buffer.byteLength(text, 'utf8') > MAX_TEXT || text.includes('\u0000')) {
    throw new Error(label + ' must be bounded text without NUL.');
  }
  // Reject invalid lone surrogate code units; UTF-8 hashes must be unambiguous.
  if (Buffer.from(text, 'utf8').toString('utf8') !== text) {
    throw new Error(label + ' contains invalid Unicode.');
  }
}

function assertRelativePath(value) {
  if (typeof value !== 'string' || !value || value.length > 1024 ||
      /[\\:\u0000-\u001f\u007f]/.test(value) || value.split('/').some(s => !s || s === '.' || s === '..')) {
    throw new Error('Target must be a normalized workspace-relative path.');
  }
}

function exactKeys(obj, fields) {
  if (!obj || typeof obj !== 'object' || Array.isArray(obj) ||
      Object.keys(obj).sort().join(',') !== [...fields].sort().join(',')) {
    throw new Error('Unexpected receipt fields.');
  }
}

function checkRange(text, start, end) {
  if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 0 ||
      start > end || end > text.length) {
    throw new Error('Selection range is stale or invalid.');
  }
  // Avoid splitting the UTF-16 surrogate pair or a CRLF newline.
  for (const i of [start, end]) {
    if (i > 0 && i < text.length && (/[\uD800-\uDBFF]/.test(text[i-1]) && /[\uDC00-\uDFFF]/.test(text[i]) ||
        text[i-1] === '\r' && text[i] === '\n')) {
      throw new Error('Selection splits a character or line ending.');
    }
  }
}

function makeRequest({relativePath, text, start, end}) {
  assertRelativePath(relativePath);
  assertText(text, 'Editor buffer');
  checkRange(text, start, end);
  return Object.freeze({
    schema: 'byteflow.review-request.v1',
    requestId: randomUUID(),
    relativePath,
    baseSha256: hash(text),
    start,
    end,
    selectedText: text.slice(start, end),
  });
}

function checkRequest(req) {
  exactKeys(req, ['schema', 'requestId', 'relativePath', 'baseSha256', 'start', 'end', 'selectedText']);
  if (req.schema !== 'byteflow.review-request.v1' || typeof req.requestId !== 'string' || !ID.test(req.requestId) ||
      typeof req.baseSha256 !== 'string' || !HASH.test(req.baseSha256) ||
      !Number.isSafeInteger(req.start) || !Number.isSafeInteger(req.end) ||
      req.start < 0 || req.end < req.start || req.end > MAX_TEXT || req.end - req.start !== req.selectedText?.length) {
    throw new Error('Invalid review request.');
  }
  assertRelativePath(req.relativePath);
  assertText(req.selectedText, 'Selected source');
}

function makeProposal(request, replacementText) {
  checkRequest(request);
  assertText(replacementText, 'Replacement');
  const {requestId, relativePath, baseSha256, start, end} = request;
  return {schema: 'byteflow.edit-proposal.v1', requestId, relativePath, baseSha256, start, end, replacementText};
}

function parseProposal(raw) {
  if (typeof raw !== 'string' || Buffer.byteLength(raw, 'utf8') > MAX_RECEIPT) {
    throw new Error('Receipt exceeds size limit.');
  }
  let proposal;
  try { proposal = JSON.parse(raw); }
  catch { throw new Error('Invalid JSON receipt.'); }
  exactKeys(proposal, ['schema', 'requestId', 'relativePath', 'baseSha256', 'start', 'end', 'replacementText']);
  if (proposal.schema !== 'byteflow.edit-proposal.v1' ||
      typeof proposal.requestId !== 'string' || !ID.test(proposal.requestId) ||
      typeof proposal.baseSha256 !== 'string' || !HASH.test(proposal.baseSha256)) {
    throw new Error('Unsupported edit proposal.');
  }
  assertRelativePath(proposal.relativePath);
  assertText(proposal.replacementText, 'Replacement');
  if (!Number.isSafeInteger(proposal.start) || !Number.isSafeInteger(proposal.end) ||
      proposal.start < 0 || proposal.start > proposal.end || proposal.end > MAX_TEXT) {
    throw new Error('Invalid proposal range.');
  }
  return Object.freeze(proposal);
}

function reviewProposal(proposal, text, relativePath, request, eol) {
  // An imported proposal is a response to an explicit, in-memory request.
  // It is not permission; require the exact request/target/selection and hash.
  checkRequest(request);
  for (const key of ['requestId', 'relativePath', 'baseSha256', 'start', 'end']) {
    if (proposal[key] !== request[key]) throw new Error('Proposal does not match the exported request.');
  }
  assertText(text, 'Editor buffer');
  if (relativePath !== proposal.relativePath || hash(text) !== proposal.baseSha256) {
    throw new Error('File or buffer has changed. Export a fresh review request.');
  }
  checkRange(text, proposal.start, proposal.end);
  if (text.slice(proposal.start, proposal.end) !== request.selectedText) {
    throw new Error('Selection has changed.');
  }
  // VS Code normalizes inserted line endings to the buffer's EOL style.
  // Reject mixed-EOL documents; normalize proposed newlines to exact preview.
  const crlf = text.includes('\r\n');
  if (eol !== undefined && eol !== '\r\n' && eol !== '\n') throw new Error('Invalid editor EOL setting.');
  if ((crlf && /(^|[^\r])\n/.test(text)) || /\r(?!\n)/.test(text)) {
    throw new Error('Mixed or unsupported line endings; normalize source first.');
  }
  const replacement = proposal.replacementText.replace(/\r\n|\r|\n/g, eol || (crlf ? '\r\n' : '\n'));
  const after = text.slice(0, proposal.start) + replacement + text.slice(proposal.end);
  assertText(after, 'Proposed editor buffer');
  if (after === text) throw new Error('Proposal contains no changes.');
  return Object.freeze({before: text, after, replacement, start: proposal.start, end: proposal.end});
}

function isFresh(snapshot, {uri, version, text, documentOpen}) {
  return documentOpen === true && uri === snapshot.uri && version === snapshot.version &&
      hash(text) === snapshot.baseSha256;
}

module.exports = {hash, makeRequest, makeProposal, parseProposal, reviewProposal, isFresh, MAX_RECEIPT};
