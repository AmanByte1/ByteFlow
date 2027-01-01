'use strict';
const fs = require('node:fs/promises');
const {constants} = require('node:fs');
const {makeProposal, MAX_RECEIPT} = require('./review');

async function readText(file) {
  const handle = await fs.open(file, constants.O_RDONLY | (constants.O_NOFOLLOW || 0));
  try {
    const info = await handle.stat();
    if (!info.isFile() || info.size > MAX_RECEIPT) throw new Error('Input must be a bounded local file.');
    const bytes = Buffer.alloc(MAX_RECEIPT + 1);
    let offset = 0;
    while (offset < bytes.length) {
      const {bytesRead} = await handle.read(bytes, offset, bytes.length-offset, offset);
      if (!bytesRead) break;
      offset += bytesRead;
    }
    if (offset > MAX_RECEIPT) throw new Error('Input exceeds limit.');
    return new TextDecoder('utf-8', {fatal:true}).decode(bytes.subarray(0,offset));
  } finally { await handle.close(); }
}

async function main(args) {
  if (args.length !== 3) throw new Error('Usage: node make-proposal.js request.json replacement.txt proposal.json');
  const [requestPath, replacementPath, outputPath] = args;
  const request = JSON.parse(await readText(requestPath));
  const replacement = await readText(replacementPath);
  const receipt = makeProposal(request, replacement);
  await fs.writeFile(outputPath, JSON.stringify(receipt, null, 2), {flag:'wx',mode:0o600});
}

if (require.main === module) main(process.argv.slice(2)).catch(() => {
  process.stderr.write('Could not create proposal. Check the local input files, format and output does not exist.\n');
  process.exitCode = 1;
});
module.exports = {main};
