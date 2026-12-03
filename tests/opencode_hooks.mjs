import assert from 'node:assert/strict';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import adapter from '../adapters/opencode.mjs';

test('OpenCode skips irrelevant tools and repeated model context', async () => {
  const state = await mkdtemp(join(tmpdir(), 'graph-loop-native-'));
  const logfile = join(state, 'bridge.jsonl');
  const script = `
    const fs = require('node:fs');
    const [log, command] = process.argv.slice(1);
    const input = JSON.parse(fs.readFileSync(0, 'utf8'));
    fs.appendFileSync(log, JSON.stringify([command, input.hook_event_name]) + '\\n');
    console.log('{}');
  `;
  const plugin = adapter({state, command:[process.execPath, '-e', script, '--', logfile]});
  const callbacks = new Map();
  const register = async (name, callback) => { callbacks.set(name, callback); };
  let notifyIdle, finish;
  const idle = new Promise(resolve => { notifyIdle = resolve; });
  const finished = new Promise(resolve => { finish = resolve; });
  let lookups = 0;
  const cleanup = await plugin.setup({
    app:{version:'fixture'},
    location:{directory:state},
    session:{
      hook:register,
      get:async ({sessionID}) => { lookups++; return {parentID:sessionID==='child'?'parent':undefined}; },
    },
    tool:{hook:register, transform:async () => {}, list:async () => []},
    event:{subscribe:async function* () { yield await idle; finish(); }},
  });
  try {
    const request = {sessionID:'parent', model:{providerID:'fixture',id:'model'}, system:[]};
    await callbacks.get('prompt')(request);
    await callbacks.get('context')(request);
    await callbacks.get('context')({...request,sessionID:'child'});
    await callbacks.get('context')(request);
    await callbacks.get('execute.before')({sessionID:'parent',tool:'grep'});
    await callbacks.get('execute.after')({sessionID:'parent',tool:'grep'});
    await callbacks.get('execute.after')({sessionID:'parent',tool:'write'});
    notifyIdle({data:{sessionID:'parent'}});
    await finished;
    assert.equal(lookups,5);
    assert.deepEqual(request.system,[]);
    const events = (await readFile(logfile,'utf8')).trim().split('\n').map(line=>JSON.parse(line));
    assert.deepEqual(events,[
      ['tools',null], ['hook','UserPromptSubmit'], ['hook','ModelContext'],
      ['hook','PostToolUse'], ['hook','Idle'],
    ]);
  } finally {
    cleanup();
    await rm(state,{recursive:true,force:true});
  }
});
