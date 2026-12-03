// Thin native V2 adapter. Input schemas come from the shared Python MCP contract.
import { spawn } from 'node:child_process';
import { writeFile } from 'node:fs/promises';
import { join } from 'node:path';

const readers = new Set(['read', 'read_file']);
const shells = new Set(['bash', 'exec_command', 'shell']);
const editors = new Set(['apply_patch', 'edit', 'multiedit', 'multi_edit', 'notebookedit', 'write', 'write_file']);

export default function adapter(options) {
  function run(args, input = {}, timeout = 300000) {
    return new Promise((resolve, reject) => {
      const child = spawn(options.command[0], [...options.command.slice(1), ...args], { stdio: ['pipe','pipe','pipe'] });
      let out = '', err = '';
      const timer = setTimeout(() => { child.kill('SIGTERM'); reject(new Error('Graph Loop bridge timed out')); }, timeout);
      child.stdout.on('data', data => { out += data; if (out.length > 1000000) child.kill(); });
      child.stderr.on('data', data => { err = (err + data).slice(-4000); });
      child.on('error', error => { clearTimeout(timer); reject(error); });
      child.on('close', code => { clearTimeout(timer); if (code !== 0) reject(new Error(err || 'Graph Loop failed')); else { try { resolve(JSON.parse(out)); } catch(e) { reject(e); } } });
      child.stdin.on('error', reject);
      child.stdin.end(JSON.stringify(input));
    });
  }
  return { id: 'graph-loop-skills', async setup(ctx) {
    const event = async (name, extra = {}) => {
      let result;
      try {
        const info=extra.session_id?await ctx.session.get({sessionID:extra.session_id}):undefined;
        if (info?.parentID) return;
        const directory=info?.location?.directory||ctx.location.directory;
        result = await run(['hook','--harness','opencode'], {cwd:directory,hook_event_name:name,...extra}, 5000);
      } catch (error) {
        console.error('Graph Loop hook:', error.message);
        return;
      }
      if (result.hookSpecificOutput?.permissionDecision === 'deny') throw new Error(result.hookSpecificOutput.permissionDecisionReason);
    };
    const schemas = await run(['tools']);
    await ctx.tool.transform(editor => {
      for (const [name, definition] of Object.entries(schemas)) editor.add({
        name:'graph_loop_' + name,description:definition.description,input:definition.inputSchema,
        execute:async input => ({content:JSON.stringify(await run(['invoke',name],input))}),
      });
    });
    await ctx.session.hook('prompt', e => event('UserPromptSubmit',{session_id:e.sessionID}));
    const models = new Map();
    await ctx.session.hook('context', async e => {
      if (!e.model) return;
      const modelKey = JSON.stringify([e.model.providerID, e.model.id]);
      if (modelKey === models.get(e.sessionID)) return;
      models.set(e.sessionID, modelKey);
      if (models.size > 64) models.delete(models.keys().next().value);
      await event('ModelContext',{session_id:e.sessionID,model:e.model});
    });
    await ctx.tool.hook('execute.before', async e => {
      const name = e.tool.toLowerCase();
      if (readers.has(name) || shells.has(name)) {
        await event('PreToolUse',{session_id:e.sessionID,tool_use_id:e.id,tool_name:e.tool,tool_input:e.input});
      }
    });
    await ctx.tool.hook('execute.after', async e => {
      const name = e.tool.toLowerCase();
      if (!readers.has(name) && !shells.has(name) && !editors.has(name)) return;
      const fields = {session_id:e.sessionID,tool_use_id:e.id,tool_name:e.tool};
      if (readers.has(name)) {
        const content = e.result?.content;
        const output = Array.isArray(content) ? content.filter(p=>p.type==='text').map(p=>p.text).join('\n') : content;
        fields.tool_response = {status:e.status,is_error:!e.result||e.result.is_error,
          output:typeof output==='string' && output.length<=128000 ? output : undefined};
      }
      await event('PostToolUse', fields);
    });
    await writeFile(join(options.state,'opencode-discovery.json'),JSON.stringify({version:ctx.app.version,tools:(await ctx.tool.list()).map(t=>t.id),at:new Date().toISOString()}));
    const controller = new AbortController();
    void (async () => {
      for await (const e of ctx.event.subscribe({types:['session.idle'],signal:controller.signal})) {
        await event('Idle',{session_id:e.data.sessionID});
      }
    })().catch(error => { if (!controller.signal.aborted) console.error('Graph Loop idle:',error.message); });
    return () => controller.abort();
  }};
}
