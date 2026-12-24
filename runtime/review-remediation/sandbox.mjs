import { spawn } from 'node:child_process';
import { readdir, lstat, readFile, readlink, statfs } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { isUtf8 } from 'node:buffer';
import { createHash, randomUUID } from 'node:crypto';
import { fileURLToPath } from 'node:url';

export const WORKSPACE_QUOTA_BYTES=512*1024*1024;
export const WORKSPACE_QUOTA_INODES=100000;
const WORKSPACE_GUARD_BYTES=8n*1024n*1024n;
const WORKSPACE_GUARD_INODES=1024n;
const WORKSPACE_NAME=/^review-workspace-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const WORKSPACE_HOLDER_NAME=/^review-workspace-holder-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

export function workspaceQuotaReached(state) {
  return state.bavail*state.bsize<=WORKSPACE_GUARD_BYTES || state.ffree<=WORKSPACE_GUARD_INODES;
}

export async function snapshot(root, {includeContent=true, baseline}={}) {
  const files = new Map();
  let size = 0, entries = 0;
  async function visit(relative) {
    for (const name of await readdir(join(root, relative))) {
      if (++entries > 50000) throw new Error('snapshot limit exceeded');
      const path = relative ? `${relative}/${name}` : name;
      const full = join(root,path), stat = await lstat(full);
      if (stat.isSymbolicLink()) files.set(path,{type:'symlink',content:await readlink(full),mode:0});
      else if (stat.isDirectory()) await visit(path);
      else if (stat.isFile()) {
        size += stat.size;
        if (size > 200*1024*1024) throw new Error('snapshot limit exceeded');
        const bytes = await readFile(full);
        const hash=createHash('sha256').update(bytes).digest('hex'),binary=!isUtf8(bytes);
        const file={type:'file',hash,mode:stat.mode & 0o111,binary};
        if(includeContent && !binary && baseline?.get(path)?.hash!==hash)file.content=bytes.toString('utf8');
        files.set(path,file);
      } else throw new Error(`special file in snapshot: ${path}`);
    }
  }
  await visit('');
  return files;
}

export function changedFiles(before, after) {
  const changes=[];
  for (const path of new Set([...before.keys(),...after.keys()])) {
    const a=before.get(path), b=after.get(path);
    if (a?.type === b?.type && a?.mode === b?.mode) {
      if (a?.type === 'file' && typeof a.hash==='string' && a.hash===b.hash) continue;
      if (a?.type !== 'file' && a?.content === b?.content) continue;
    }
    if ((a && a.type !== 'file') || (b && b.type !== 'file') || a?.binary || b?.binary ||
        (a && b && a.mode !== b.mode) || (!a && b?.mode)) throw new Error(`special, binary or mode-only change: ${path}`);
    if(b && typeof b.content!=='string')throw new Error(`Missing changed file content: ${path}`);
    changes.push({path,type:'file',content:b?.content ?? null});
  }
  return changes;
}

export function runCommand(command,args,{timeoutMs=30000,env={},input='',maxOutput=2*1024*1024,cwd}={}) {
  if(process.platform==='win32')return Promise.resolve({code:126,stdout:'',stderr:'Process-group supervision requires a POSIX host'});
  return new Promise(resolveResult=>{
    const child=spawn(command,args,{cwd,detached:true,env:{PATH:process.env.PATH,HOME:process.env.HOME,
      ...(process.env.DOCKER_HOST?{DOCKER_HOST:process.env.DOCKER_HOST}:{}),...env},stdio:['pipe','pipe','pipe']});
    const chunks={stdout:[],stderr:[]};let forced=null,outputBytes=0,groupKilled=false;
    const killGroup=()=>{
      if(groupKilled||!child.pid)return;
      try{process.kill(-child.pid,'SIGKILL');groupKilled=true;}
      catch(error){if(error.code==='ESRCH')groupKilled=true;else forced=126;}
    };
    const stop=code=>{forced??=code;killGroup();};
    const timer=setTimeout(()=>stop(124),timeoutMs);
    child.stdin.on('error',()=>{});
    const collect=(stream,data)=>{
      const remaining=Math.max(0,maxOutput-outputBytes);
      outputBytes+=data.byteLength;
      chunks[stream].push(data.subarray(0,remaining));
      if(outputBytes>maxOutput)stop(125);
    };
    child.stdout.on('data',data=>collect('stdout',data));
    child.stderr.on('data',data=>collect('stderr',data));
    child.on('error',()=>{clearTimeout(timer);killGroup();resolveResult({code:127,stdout:'',stderr:'command unavailable'});});
    child.on('close',code=>{clearTimeout(timer);killGroup();resolveResult({code:forced??code??1,stdout:Buffer.concat(chunks.stdout).toString(),stderr:Buffer.concat(chunks.stderr).toString()});});
    child.stdin.end(input);
  });
}

function mountPath(value) {
  const path=resolve(value);
  if(/[\r\n,"]/.test(path))throw new Error('Unsupported Docker mount path');
  return path;
}

function quotaWorkspace(root) {
  if(!root || root.type!=='quota-volume' || !WORKSPACE_NAME.test(root.name) ||
      !WORKSPACE_HOLDER_NAME.test(root.holder) || typeof root.controllerDir!=='string')
    throw new Error('Invalid quota workspace');
  return {...root,controllerDir:mountPath(root.controllerDir)};
}

function workspaceMount(root,readonly=false) {
  if(typeof root==='string') {
    const source=mountPath(root);
    // Writable candidate storage must be the guarded quota volume, never a host bind mount.
    if(!readonly)throw new Error('Writable workspaces require a quota volume');
    return `type=bind,src=${source},dst=/workspace,readonly`;
  }
  const workspace=quotaWorkspace(root);
  return `type=volume,src=${workspace.name},dst=/workspace,volume-nocopy${readonly?',readonly':''}`;
}

export function workspaceVolumeCreateArgs(name,{uid=process.getuid?.()??1000,gid=process.getgid?.()??1000}={}) {
  if(!WORKSPACE_NAME.test(name) || !Number.isSafeInteger(uid) || uid<0 || !Number.isSafeInteger(gid) || gid<0)
    throw new Error('Invalid quota workspace identity');
  const options=`nodev,nosuid,size=${WORKSPACE_QUOTA_BYTES},nr_inodes=${WORKSPACE_QUOTA_INODES},uid=${uid},gid=${gid},mode=0700`;
  return ['volume','create','--driver','local','--opt','type=tmpfs','--opt','device=tmpfs','--opt',`o=${options}`,name];
}

export function boxArgs(image,root,command,{name,readonly=false,network,verifierDir,controllerDir,baselineDir,archivePath,env={}}={}) {
  const workspace=typeof root==='string'?null:quotaWorkspace(root);
  const args=['run','--rm','--init','-i','--name',name,'--read-only','--cap-drop=ALL',
    '--security-opt=no-new-privileges','--pids-limit=256','--memory=2g','--cpus=2',
    '--user',`${process.getuid?.()??1000}:${process.getgid?.()??1000}`,
    '--tmpfs','/tmp:rw,nosuid,nodev,size=512m','-e','HOME=/tmp/home',
    '--mount',workspaceMount(root,readonly)];
  if(network)args.push(`--network=${network}`);
  const trustedController=workspace&&!readonly?workspace.controllerDir:controllerDir&&mountPath(controllerDir);
  if(trustedController)args.push('--mount',`type=bind,src=${trustedController},dst=/controller,readonly`);
  if(baselineDir)args.push('--mount',`type=bind,src=${mountPath(baselineDir)},dst=/baseline,readonly`);
  if(archivePath)args.push('--mount',`type=bind,src=${mountPath(archivePath)},dst=/input/source.tar.gz,readonly`);
  if(verifierDir)args.push('--mount',`type=bind,src=${mountPath(verifierDir)},dst=/verifier,readonly`);
  for(const key of Object.keys(env)) {
    if(!/^[A-Z][A-Z0-9_]*$/.test(key))throw new Error('invalid environment name');
    args.push('-e',key);
  }
  const guarded=workspace&&!readonly?['node','/controller/sandbox.mjs','quota-run',...command]:command;
  return [...args,image,...guarded];
}

export async function createQuotaWorkspace(image,controllerDir) {
  const id=randomUUID(),name=`review-workspace-${id}`,holder=`review-workspace-holder-${id}`;
  const workspace={type:'quota-volume',name,holder,controllerDir:mountPath(controllerDir)};
  try {
    // A failed or timed-out create may still have created the volume, so cleanup covers it.
    const created=await runCommand('docker',workspaceVolumeCreateArgs(name),{timeoutMs:30000});
    if(created.code!==0)throw new Error('Quota-backed workspace volume is unavailable');
    if(created.stdout.trim()!==name)throw new Error('Quota-backed workspace volume was not confirmed');
    const held=await runCommand('docker',['run','--rm','-d','--init','--name',holder,'--read-only',
      '--cap-drop=ALL','--security-opt=no-new-privileges','--pids-limit=16','--memory=64m','--cpus=.25',
      '--network=none','--user',`${process.getuid?.()??1000}:${process.getgid?.()??1000}`,
      '--tmpfs','/tmp:rw,nosuid,nodev,size=16m','--mount',workspaceMount(workspace),image,
      'node','-e','setInterval(()=>{},2147483647)'],{timeoutMs:30000});
    if(held.code!==0)throw new Error('Quota-backed workspace could not be mounted');
    const inspected=await runCommand('docker',['inspect','--format','{{.State.Running}}',holder],{timeoutMs:15000});
    if(inspected.code!==0 || inspected.stdout.trim()!=='true')throw new Error('Quota workspace holder is not running');
    return workspace;
  } catch(error) {
    try {await removeQuotaWorkspace(workspace);}
    catch(cleanupError) {throw new AggregateError([error,cleanupError],'Quota workspace setup and cleanup failed');}
    throw error;
  }
}

async function removeDockerResource(kind,name) {
  const args=kind==='container'?['rm','--force',name]:kind==='network'?['network','rm',name]:['volume','rm','--force',name];
  const removed=await runCommand('docker',args,{timeoutMs:15000});
  if(removed.code===0)return;
  // --rm may have removed it already. A daemon error is not proof of absence.
  const listed=await runCommand('docker',[kind,'ls',...(kind==='container'?['--all']:[]),
    '--filter',`name=${name}`,'--format',kind==='container'?'{{.Names}}':'{{.Name}}'],{timeoutMs:15000});
  if(listed.code!==0 || listed.stdout.split(/\r?\n/).includes(name))
    throw new Error(`Docker cleanup could not confirm removal of ${kind} ${name}`);
}

export async function removeQuotaWorkspace(root) {
  const workspace=quotaWorkspace(root),failures=[];
  for(const [kind,name] of [['container',workspace.holder],['volume',workspace.name]]) {
    try {await removeDockerResource(kind,name);} catch(error) {failures.push(error);}
  }
  if(failures.length)throw new AggregateError(failures,'Quota workspace cleanup failed');
}

export async function runBox(image,root,command,options={}) {
  const name=`review-remediation-${randomUUID()}`;
  try {
    return await runCommand('docker',boxArgs(image,root,command,{...options,name}),options);
  } finally {
    await removeDockerResource('container',name);
  }
}

export async function changedQuotaFiles(image,root,baselineDir) {
  const workspace=quotaWorkspace(root);
  const result=await runBox(image,workspace,['node','/controller/sandbox.mjs','diff'],{
    readonly:true,network:'none',controllerDir:workspace.controllerDir,baselineDir,
    timeoutMs:30000,maxOutput:8*1024*1024,
  });
  if(result.code!==0)throw new Error('Workspace snapshot failed');
  let changes;
  try {changes=JSON.parse(result.stdout);}
  catch {throw new Error('Invalid workspace snapshot');}
  if(!Array.isArray(changes))throw new Error('Invalid workspace snapshot');
  return changes;
}

/** The agent joins an internal-only network; only a trusted proxy has egress. */
export async function runWithInferenceProxy(image,root,command,{proxyEnvironment,controllerDir,...options}) {
  const id=randomUUID(),network=`review-net-${id}`,proxy=`review-proxy-${id}`;
  const docker=async(args,extra={})=>{
    const result=await runCommand('docker',args,{timeoutMs:30000,...extra});
    if(result.code!==0)throw new Error('Inference network setup failed');
    return result;
  };
  try {
    await docker(['network','create','--internal',network]);
    const args=['run','--rm','-d','--init','--name',proxy,'--read-only','--cap-drop=ALL',
      '--security-opt=no-new-privileges','--pids-limit=64','--memory=256m','--cpus=1',
      '--user',`${process.getuid?.()??1000}:${process.getgid?.()??1000}`,'--network=bridge',
      '--tmpfs','/tmp:rw,nosuid,nodev,size=64m',
      '--mount',`type=bind,src=${mountPath(controllerDir)},dst=/controller,readonly`];
    for(const key of Object.keys(proxyEnvironment))args.push('-e',key);
    await docker([...args,image,'node','/controller/inference-proxy.mjs'],{env:proxyEnvironment});
    await docker(['network','connect','--alias','inference',network,proxy]);
    await docker(['exec',proxy,'node','--input-type=module','-e',
      "for(let i=0;i<10;i++){try{const r=await fetch('http://127.0.0.1:8080/health');if(r.ok)process.exit(0);}catch{}await new Promise(r=>setTimeout(r,200));}process.exit(1);"]);
    return await runBox(image,root,command,{...options,network});
  } finally {
    const failures=[];
    for(const [kind,name] of [['container',proxy],['network',network]]) {
      try { await removeDockerResource(kind,name); } catch(error) { failures.push(error); }
    }
    if(failures.length)throw new AggregateError(failures,'Inference resource cleanup failed');
  }
}

/**
 * Runs a writable workspace command and kills its process group as the quota
 * volume nears either ceiling. A child that finishes while a probe is pending
 * keeps its own exit status.
 */
export async function runQuotaGuard(command,{root='/workspace',probe=statfs,intervalMs=25}={}) {
  if(!command.length)return 126;
  const child=spawn(command[0],command.slice(1),{detached:true,stdio:'inherit',env:process.env});
  const state={finished:false,spawnFailed:false};
  const killGroup=()=>{
    if(!child.pid)return true;
    try {process.kill(-child.pid,'SIGKILL');return true;}
    catch(error) {return error.code==='ESRCH';}
  };
  child.on('error',()=>{state.spawnFailed=true;killGroup();});
  const completion=new Promise(resolveResult=>child.on('close',code=>{
    state.finished=true;resolveResult(code);
  }));
  const monitor=(async()=>{
    while(!state.finished) {
      let guardCode=0;
      try {if(workspaceQuotaReached(await probe(root,{bigint:true})))guardCode=125;}
      catch {guardCode=126;}
      if(state.finished)return 0;
      if(guardCode)return killGroup()?guardCode:126;
      await new Promise(resolveDelay=>setTimeout(resolveDelay,intervalMs));
    }
    return 0;
  })();
  const guardCode=await Promise.race([monitor,completion.then(()=>0)]);
  if(guardCode)return guardCode;
  const [code]=await Promise.all([completion,monitor]);
  if(state.spawnFailed)return 127;
  return code??1;
}

async function internalMain() {
  if(process.argv[2]==='quota-run')return runQuotaGuard(process.argv.slice(3));
  if(process.argv[2]==='diff') {
    const before=await snapshot('/baseline',{includeContent:false});
    const after=await snapshot('/workspace',{baseline:before});
    const output=JSON.stringify(changedFiles(before,after));
    await new Promise((resolveWrite,rejectWrite)=>process.stdout.write(output,error=>error?rejectWrite(error):resolveWrite()));
    return 0;
  }
  return 126;
}

if(process.argv[1] && resolve(process.argv[1])===fileURLToPath(import.meta.url)) {
  let code;
  try {code=await internalMain();}
  catch {code=126;}
  // Exit now: a guarded process group that could not be killed must not keep the guard alive.
  process.exit(code);
}
