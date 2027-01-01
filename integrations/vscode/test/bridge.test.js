'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {tmpdir} = require('node:os');
const {main} = require('../make-proposal');
const {makeRequest,parseProposal,reviewProposal} = require('../review');

test('local bridge request + replacement produces matching proposal; no overwrite',async()=>{
  const folder=await fs.mkdtemp(path.join(tmpdir(),'byteflow-bridge-'));
  try {
    const [rq, rp, out]=['request.json','replacement.txt','proposal.json'].map(x=>path.join(folder,x));
    const text='let n=1;\n';
    const request=makeRequest({relativePath:'example.js',text,start:0,end:text.length});
    await fs.writeFile(rq,JSON.stringify(request));
    await fs.writeFile(rp,'let n=3;\n');
    await main([rq,rp,out]);
    const proposal=parseProposal(await fs.readFile(out,'utf8'));
    assert.equal(reviewProposal(proposal,text,request.relativePath,request).after,'let n=3;\n');
    await assert.rejects(main([rq,rp,out]),/exists/i);
  } finally {await fs.rm(folder,{recursive:true,force:true});}
});
