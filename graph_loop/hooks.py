"""Primary lifecycle adapters and Spotify-derived Shunt routing.
Routing ported from Spotify Shunt 0.2.0 (Apache-2.0), modified for native CLI tools,
modern hook output, instruction exemptions, exact cwd, and targeted head/tail reads.
"""
import fcntl, os, re, shlex, subprocess, sys, time
from pathlib import Path
from .common import *
from . import runtime

INSTRUCTIONS={'AGENTS.md','CLAUDE.md','SKILL.md','GEMINI.md'}
READ_TOOLS={'read','read_file'}
SHELL_TOOLS={'bash','exec_command','shell'}
EDIT_TOOLS={'apply_patch','edit','multi_edit','multiedit','notebookedit','write','write_file'}
PROMPT_REFRESH_INTERVAL=30

def routing(repo,event):
    args=event.get('tool_input',{});name=event.get('tool_name','').lower()
    if not isinstance(args,dict):return None
    threshold=os.environ.get('SHUNT_MIN_LINES','350')
    minimum=int(threshold) if threshold.isdigit() else 350
    def large(raw):
        if not isinstance(raw,str) or not raw:return None
        path=(repo/os.path.expandvars(os.path.expanduser(raw))).resolve()
        if path.name in INSTRUCTIONS or path.suffix.lower() in ('.pdf','.png','.jpg','.jpeg','.gif','.webp'):return None
        try:
            if not path.is_file():return None
            with path.open('rb') as f:
                lines=0
                for chunk in iter(lambda:f.read(65536),b''):
                    lines+=chunk.count(b'\n')
                    trailing_line=not chunk.endswith(b'\n')
                    if lines+trailing_line>minimum:return f'shunt: File exceeds {minimum} lines. Use bulk-reader or request a specific range.'
        except (OSError,ValueError):return None
        return None
    if name in READ_TOOLS:
        if any(args.get(k) is not None for k in ('offset','limit','start_line','end_line','startLine','endLine')):return None
        return large(args.get('file_path',args.get('filePath',args.get('path'))))
    if name in SHELL_TOOLS:
        command=args.get('command',args.get('cmd',''))
        if not isinstance(command,str) or '|' in command or '>' in command:return None
        try:tokens=shlex.split(command)
        except ValueError:return None
        if not tokens or tokens[0] not in ('cat','head','tail','less','more'):return None
        remaining=tokens[1:]
        if tokens[0] in ('head','tail'):
            for i,t in enumerate(remaining):
                if re.fullmatch(r'-\d+',t) or (t in ('-n','-c','--lines','--bytes') and i+1<len(remaining) and remaining[i+1].isdigit()):return None
        for token in remaining:
            if token.startswith('-'):continue
            reason=large(token)
            if reason:return reason
    return None

def receipt_source(repo,cwd,args):
    if not isinstance(args,dict):return None
    raw=args.get('file_path',args.get('filePath',args.get('path')))
    if not isinstance(raw,str) or not raw:return None
    path=source_path(repo,str(cwd/raw))
    data,mode=runtime.read_source(path)
    lines=len(data.decode('utf-8').splitlines())
    start=args.get('offset',args.get('start_line',args.get('startLine',1)))
    limit=args.get('limit')
    end=args.get('end_line',args.get('endLine',lines))
    if type(start) is not int or type(end) is not int or (limit is not None and type(limit) is not int):return None
    end=min(lines,end,start+limit-1 if limit is not None else lines)
    if not 1<=start<=end or end-start>=500:return None
    return {'path':str(path.relative_to(repo)),'hash':sha(data),'mode':mode,'start':start,'end':end}

def edit_time(directory):
    try:return (directory/'hook-edits').stat().st_mtime_ns
    except FileNotFoundError:return 0

def queue_refresh(ctx,repo,directory,*,after_edit=False):
    if (after_edit and not edit_time(directory)) or not ctx.config().get('graphify'):return
    directory.mkdir(parents=True,exist_ok=True)
    with (directory/'hook-refresh.lock').open('a+b') as lease:
        try:fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return
        stat=os.fstat(lease.fileno())
        last_attempt=stat.st_mtime_ns if stat.st_size else 0
        if edit_time(directory)<=last_attempt and (
            after_edit or time.time_ns()-last_attempt<PROMPT_REFRESH_INTERVAL*10**9
        ):return
        if not stat.st_size:
            lease.write(b'1')
            lease.flush()
        os.utime(lease.fileno(),None)
        # The detached child keeps the lease after this hook returns.
        subprocess.Popen([sys.executable,str(SOURCE/'gl.py'),'--state-dir',str(ctx.state),'--repo',str(repo),'hook-refresh'],
            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            start_new_session=True,pass_fds=(lease.fileno(),))

def background_refresh(ctx,repo):
    directory=ctx.local(repo)
    before=edit_time(directory)
    try:
        result=runtime.refresh(ctx,repo,semantic=False)
    except ValueError:
        if edit_time(directory)==before:raise
    else:
        if edit_time(directory)==before:return result
    return runtime.refresh(ctx,repo,semantic=False)

def lifecycle(ctx,repo,harness,event):
    if os.environ.get('GRAPH_LOOP_WORKER')=='1':return {}
    kind=event.get('hook_event_name')
    name=str(event.get('tool_name','')).lower()
    if kind=='PreToolUse' and name not in READ_TOOLS|SHELL_TOOLS:return {}
    if kind=='PostToolUse' and name not in READ_TOOLS|SHELL_TOOLS|EDIT_TOOLS:return {}
    if kind not in ('UserPromptSubmit','Stop','Idle','ModelContext','PreToolUse','PostToolUse'):return {}
    if kind=='Stop' and event.get('stop_hook_active'):return {}
    cwd=Path(repo).expanduser().resolve()
    try:repo=checkout(cwd)
    except ValueError:return {}
    directory=ctx.state/'checkouts'/checkout_id(repo)

    if kind in ('UserPromptSubmit','ModelContext'):
        model=event.get('model')
        if model and isinstance(model,(str,dict)):
            model_file=directory/'primary-models'/f'{harness}.json'
            if load(model_file,{}).get('model')!=model:
                save(model_file,{'model':model,'at':now()})
        if kind=='UserPromptSubmit':queue_refresh(ctx,repo,directory)
        return {}
    if kind in ('Stop','Idle'):
        queue_refresh(ctx,repo,directory,after_edit=True)
        return {}

    if kind=='PreToolUse':
        reason=routing(cwd,event)
        if reason:return {'hookSpecificOutput':{'hookEventName':kind,'permissionDecision':'deny','permissionDecisionReason':reason}}
    elif name in SHELL_TOOLS|EDIT_TOOLS:
        directory.mkdir(parents=True,exist_ok=True)
        (directory/'hook-edits').touch()
    if name not in READ_TOOLS:return {}

    session=event.get('session_id')
    tool=event.get('tool_use_id',event.get('tool_call_id'))
    if not isinstance(session,str) or not session or not isinstance(tool,str) or not tool:return {}
    event_file=directory/'tool-pending'/f'{sha(canonical([session,tool]).encode())}.json'
    if kind=='PreToolUse':
        try:
            read=receipt_source(repo,cwd,event.get('tool_input'))
            if read:save(event_file,read)
        except (ValueError,OSError,UnicodeError):pass
        return {}

    read=load(event_file)
    event_file.unlink(missing_ok=True)
    response=event.get('tool_response')
    if read and isinstance(response,dict) and not response.get('is_error') and response.get('status') not in ('error','failed'):
        file=response.get('file')
        observed=file.get('content') if isinstance(file,dict) else response.get('output',response.get('content'))
        if isinstance(observed,list):observed=''.join(p.get('text','') for p in observed if isinstance(p,dict))
        if isinstance(observed,str):observed='\n'.join(re.sub(r'^\s*\d+(?:→|\t|\| |: ?)', '', line) for line in observed.splitlines())
        if isinstance(observed,str):
            try:
                fields=runtime.source_excerpt(repo,read['path'],read['start'],read['end'])
                excerpt=fields['excerpt'].strip()
                if fields['source_hash']==read['hash'] and fields['source_mode']==read['mode'] and excerpt and excerpt in observed:
                    record=provenance(repo,path=read['path'])
                    runtime.receipt(ctx,repo,'source',{**fields,'session_id':session,'tool_call_id':tool},True,record)
            except (ValueError,OSError,UnicodeError):pass
    return {}

def git_hooks(ctx,repo):
    repo=checkout(repo);directory=ctx.local(repo);manifest=load(directory/'git-hooks.json',[])
    known={v['path']:v for v in manifest};entries=[]
    hooks=Path(git(repo,'rev-parse','--git-path','hooks').decode().strip())
    if not hooks.is_absolute():hooks=repo/hooks
    hooks.mkdir(parents=True,exist_ok=True)
    command=shlex.join([sys.executable,str(SOURCE/'gl.py'),'--state-dir',str(ctx.state),'git-refresh'])
    for name in ('post-commit','post-checkout','post-merge','post-rewrite'):
        path=hooks/name;prior=known.get(str(path));backup=directory/'original-git-hooks'/name
        if prior and path.is_file() and sha(path.read_bytes())!=read['hash']:raise ValueError('Git hook edited after installation: '+str(path))
        if not prior and (path.exists() or path.is_symlink()):
            import shutil
            backup.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(path,backup)
        script='#!/bin/sh\n# graph-loop-skills owned post hook\nstatus=0\n'
        if backup.exists():script+=shlex.quote(str(backup))+' "$@" || status=$?\n'
        script+=command+' >/dev/null 2>&1 || true\nexit "$status"\n'
        atomic(path,script);path.chmod(0o755)
        entries.append({'path':str(path),'hash':sha(script.encode()),'backup':str(backup) if backup.exists() else None})
    save(directory/'git-hooks.json',entries)
    save(directory/'registered.json',provenance(repo))
    return {'hooks':[e['path'] for e in entries]}

def restore_git_hooks(ctx):
    import shutil
    for manifest in (ctx.state/'checkouts').glob('*/git-hooks.json'):
        for entry in load(manifest,[]):
            path=Path(entry['path'])
            if path.is_file() and sha(path.read_bytes())==entry['hash']:
                if entry['backup']:shutil.copy2(entry['backup'],path)
                else:path.unlink()
