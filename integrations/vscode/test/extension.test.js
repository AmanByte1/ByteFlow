'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const {tmpdir} = require('node:os');
const path = require('node:path');
const Module = require('node:module');
const {makeProposal} = require('../review');

function uri(file) { return {scheme:'file', fsPath:file, toString:() => 'file://' + file}; }

async function setup() {
  const root = await fs.mkdtemp(path.join(tmpdir(), 'byteflow-vscode-fixture-'));
  const source = path.join(root, 'example.js');
  await fs.writeFile(source, 'let n = 1;\n');
  let text = 'let n = 1;\n';
  let edited = 0;
  let provider;
  let diff;
  let approval = true;
  const errors = [];
  const commands = new Map();
  const document = {
    uri: uri(source), version: 1, isClosed:false, isUntitled:false, eol: 1,
    getText: () => text,
    positionAt: offset => offset,
    offsetAt: position => position
  };
  const editor = {
    document, selection:{isEmpty:true}, selections:[{isEmpty:true}],
    async edit(builder) {
      edited++;
      builder({replace(range, replacement) {
        text = text.slice(0, range.start) + replacement + text.slice(range.end);
      }});
      document.version++;
      return true;
    }
  };
  const requestFile = path.join(root, 'request.json');
  const proposalFile = path.join(root, 'proposal.json');
  const vscode = {
    env: {},
    EndOfLine:{CRLF:2},
    Range: class {constructor(start,end) {this.start=start;this.end=end;}},
    Uri:{parse: value => ({toString:()=>value})},
    workspace:{
      isTrusted:true,
      getWorkspaceFolder:()=>({uri:uri(root)}),
      registerTextDocumentContentProvider(_, value){provider=value; return {dispose(){}};}
    },
    commands:{
      registerCommand(id, fn){commands.set(id,fn); return {dispose(){}};},
      async executeCommand(id,left,right) {
        assert.equal(id,'vscode.diff');
        diff=[provider.provideTextDocumentContent(left),provider.provideTextDocumentContent(right)];
      }
    },
    window:{
      activeTextEditor:editor,
      async showWarningMessage(_, options, button){ assert.equal(options?.modal,true); return approval?button:undefined; },
      async showSaveDialog(){return uri(requestFile);},
      async showOpenDialog(){return [uri(proposalFile)];},
      async showTextDocument(doc){assert.equal(doc,document);return editor;},
      showInformationMessage(){},
      showErrorMessage(message){errors.push(message);}
    }
  };
  const old = Module._load;
  try {
    Module._load = function(name,...args) {return name === 'vscode' ? vscode : old.call(this,name,...args);};
    delete require.cache[require.resolve('../extension')];
    require('../extension').activate({subscriptions:[]});
  } finally {Module._load=old;}
  const run = name => commands.get('byteflow.' + name)();
  async function stage() {
    await run('exportReviewRequest');
    const request=JSON.parse(await fs.readFile(requestFile,'utf8'));
    await fs.writeFile(proposalFile,JSON.stringify(makeProposal(request,'let n = 2;\n')));
    await run('reviewProposal');
  }
  return {root,source,document,vscode,errors,run,stage,close:()=>fs.rm(root,{force:true,recursive:true}),
    setApproval: value=>approval=value, getDiff:()=>diff, getEdited:()=>edited,
    mutate: ()=>{text+='// changed\n';document.version++;}, getText:()=>text};
}

test('mock editor: real local receipt to exact diff; only explicit apply edits buffer', async () => {
  const f = await setup();
  try {
    await f.stage();
    assert.deepEqual(f.getDiff(), ['let n = 1;\n','let n = 2;\n']);
    assert.equal(f.getEdited(), 0);
    f.setApproval(false);
    await f.run('applyReviewedProposal');
    assert.equal(f.getEdited(), 0);
    f.setApproval(true);
    await f.run('applyReviewedProposal');
    assert.equal(f.getEdited(), 1);
    assert.equal(f.getText(), 'let n = 2;\n');
    assert.equal(await fs.readFile(f.source,'utf8'), 'let n = 1;\n');
    assert.deepEqual(f.errors,[]);
    await f.run('applyReviewedProposal');
    assert.equal(f.getEdited(), 1);
  } finally {await f.close();}
});

test('mock editor: stale version prevents applying previously reviewed edit', async () => {
  const f = await setup();
  try {
    await f.stage();
    f.mutate();
    await f.run('applyReviewedProposal');
    assert.equal(f.getEdited(),0);
    assert.match(f.errors.at(-1), /changed/);
  } finally {await f.close();}
});

test('mock editor: untrusted and remote workspace refuse all commands', async () => {
  const f = await setup();
  try {
    f.vscode.workspace.isTrusted = false;
    await f.run('exportReviewRequest');
    assert.match(f.errors.at(-1),/trusted local desktop/);
    f.vscode.workspace.isTrusted = true;
    f.vscode.env.remoteName = 'ssh-remote';
    await f.run('exportReviewRequest');
    assert.match(f.errors.at(-1),/trusted local desktop/);
    assert.equal(f.getEdited(),0);
  } finally {await f.close();}
});
