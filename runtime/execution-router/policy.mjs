import { createReadStream } from 'node:fs';
import { readFile, realpath, stat, lstat, readlink, opendir } from 'node:fs/promises';
import path from 'node:path';
import os from 'node:os';
import { createHash } from 'node:crypto';
import { execFile, spawn } from 'node:child_process';
import { promisify } from 'node:util';
import { codexAdapter, processSupervisor } from './codex.mjs';
import { doctorClaude } from './claude.mjs';

export const VERSION = '1.2.0';
export const exec = promisify(execFile);
const REASONS = new Set(['missing-capability','execution-lifecycle','local-harness','explicit-user-choice']);
const ACTIONS = new Set(['read','edit','test']);
const TASK_FIELDS = new Set(['schema_version','task_id','project','objective','workspace','profile','actions','source_write_authorized','delegation_reason','delegation_detail','acceptance_criteria','references','parent_run_id','review_context']);
const FINGERPRINT_LIMITS=Object.freeze({milliseconds:30000,entries:300000,fileBytes:1024*1024*1024,metadataBytes:32*1024*1024});
function check(ok, message) { if (!ok) throw new Error(message); }
function canonical(value) {
 if (Array.isArray(value)) return value.map(canonical);
 if (value && typeof value === 'object') return Object.fromEntries(Object.keys(value).sort().map(k=>[k,canonical(value[k])]));
 return value;
}
export function digest(value) { return createHash('sha256').update(typeof value==='string' || Buffer.isBuffer(value)?value:JSON.stringify(canonical(value))).digest('hex'); }
export function contained(root, target) { const rel=path.relative(root,target); return rel==='' || (!path.isAbsolute(rel) && rel!=='..' && !rel.startsWith(`..${path.sep}`)); }
export function taskId(id) { check(typeof id==='string' && /^[a-z0-9][a-z0-9_-]{0,79}$/.test(id),'Invalid task_id'); return id; }
function text(value, name, max=12000) { check(typeof value==='string' && value.trim().length>0 && value.length<=max,`Invalid ${name}`); }
function expand(value, base) { text(value,'path',4096); return path.resolve(base, value==='~'?os.homedir():value.startsWith('~/')?path.join(os.homedir(),value.slice(2)):value); }
async function canonicalPath(filename) {
 let parent=path.resolve(filename),tail='';
 for (;;) {
  try {return path.join(await realpath(parent),tail);}
  catch (error) {
   if(error.code!=='ENOENT')throw error;
   const next=path.dirname(parent);
   if(next===parent)throw error;
   tail=path.join(path.basename(parent),tail);parent=next;
  }
 }
}
const gitPathDecoder=new TextDecoder('utf-8',{fatal:true,ignoreBOM:true});
function decodeGitPath(bytes) {
 try{return gitPathDecoder.decode(bytes);}
 catch{throw new Error('Git paths must be valid UTF-8 for safe fingerprinting');}
}
function nulPaths(bytes) {
 const names=[];let start=0;
 for(let index=0;index<bytes.length;index++)if(bytes[index]===0){if(index>start)names.push(decodeGitPath(bytes.subarray(start,index)));start=index+1;}
 check(start===bytes.length,'Malformed NUL-delimited Git paths');
 return names;
}
export async function executableIdentity(profile) {
 return ['codex','claude'].includes(profile.adapter)?codexAdapter.executableIdentity(profile):null;
}
function fingerprintBudget() {
 const controller=new AbortController(),deadlineError=new Error('Workspace fingerprint exceeded its 30 second deadline; use a smaller worktree');
 const deadlineAt=Date.now()+FINGERPRINT_LIMITS.milliseconds;
 const timer=setTimeout(()=>controller.abort(deadlineError),FINGERPRINT_LIMITS.milliseconds);
 let entries=0,fileBytes=0,metadataBytes=0;
 const checkDeadline=()=>{if(!controller.signal.aborted && Date.now()>=deadlineAt)controller.abort(deadlineError);if(controller.signal.aborted)throw deadlineError;};
 const add=(value,amount,limit,message)=>{checkDeadline();check(Number.isSafeInteger(amount)&&amount>=0,'Invalid workspace fingerprint accounting');const next=value+amount;check(next<=limit,message);return next;};
 return {
  signal:controller.signal,
  check:checkDeadline,
  entry(){entries=add(entries,1,FINGERPRINT_LIMITS.entries,'Workspace fingerprint exceeds aggregate entry limit; use a smaller worktree');},
  fileBytes(amount){fileBytes=add(fileBytes,amount,FINGERPRINT_LIMITS.fileBytes,'Workspace fingerprint exceeds aggregate file byte limit; use a smaller worktree');},
  metadataBytes(amount){metadataBytes=add(metadataBytes,amount,FINGERPRINT_LIMITS.metadataBytes,'Workspace fingerprint exceeds aggregate Git metadata limit; use a smaller worktree');},
  async wait(promise) {
   // Observe late rejections even when the deadline wins or has already passed.
   promise=Promise.resolve(promise);promise.catch(()=>{});
   checkDeadline();let abort;
   const deadline=new Promise((_,reject)=>{abort=()=>reject(deadlineError);controller.signal.addEventListener('abort',abort,{once:true});if(controller.signal.aborted)abort();});
   try{const result=await Promise.race([promise,deadline]);checkDeadline();return result;}
   catch(error){checkDeadline();throw error;}
   finally{controller.signal.removeEventListener('abort',abort);}
  },
  close(){clearTimeout(timer);if(!controller.signal.aborted)controller.abort();}
 };
}
async function* fingerprintDirectory(directory,budget) {
 const opening=opendir(directory,{encoding:'buffer'});let handle;
 // A handle that opens after the deadline is closed instead of leaking.
 try{handle=await budget.wait(opening);}
 catch(error){void opening.then(late=>late.close(),()=>{}).catch(()=>{});throw error;}
 try {
  for(;;) {
   const entry=await budget.wait(handle.read());
   if(entry===null)return;
   budget.entry();yield entry;
  }
 } finally {
  const closing=handle.close();
  if(budget.signal.aborted)void closing.catch(()=>{});
  else await budget.wait(closing);
 }
}
async function hashFile(filename,budget) {
 const hash=createHash('sha256');
 try {
  for await(const chunk of createReadStream(filename,{signal:budget.signal})) {
   budget.fileBytes(chunk.length);hash.update(chunk);
  }
 } catch(error) {budget.check();throw error;}
 budget.check();return hash.digest('hex');
}
async function* trackedEntries(workspace,budget) {
 budget.check();
 const child=spawn('git',['-c','core.fsmonitor=false','-c','core.hooksPath=/dev/null','-C',workspace,'ls-files','--cached','--stage','-z'],{env:cleanEnvironment(),stdio:['ignore','pipe','ignore'],signal:budget.signal,killSignal:'SIGKILL'});
 let error,remaining=[],remainingBytes=0;
 child.on('error',e=>{error=e;});
 const completion=new Promise(resolve=>child.once('close',(code,signal)=>resolve({code,signal})));
 try {
  for await(const chunk of child.stdout) {
   budget.metadataBytes(chunk.length);
   let start=0,index;
   while((index=chunk.indexOf(0,start))!==-1) {
    const fragment=chunk.subarray(start,index);
    if(remaining.length) {
     remaining.push(fragment);yield Buffer.concat(remaining,remainingBytes+fragment.length);
     remaining=[];remainingBytes=0;
    } else yield fragment;
    start=index+1;
   }
   if(start<chunk.length){const fragment=chunk.subarray(start);remaining.push(fragment);remainingBytes+=fragment.length;}
  }
  const exit=await completion;
  budget.check();check(!error && exit.code===0 && remainingBytes===0,'Failed to stream tracked Git metadata');
 } finally {
  if(child.exitCode===null && child.signalCode===null)child.kill('SIGKILL');
 }
}
export function routeTask(facts={}) {
 check(facts && typeof facts==='object' && !Array.isArray(facts),'Route facts must be an object');
 const version=Object.hasOwn(facts,'contract_version')?facts.contract_version:1;
 check(version===1 || version===2,'Unsupported routing contract_version');
 if(version===1)for(const key of ['delegate_available','host_delegation_required'])check(!Object.hasOwn(facts,key),`${key} requires contract_version 2`);
 for(const key of ['authority_blocked','native_available','local_available',...(version===2?['delegate_available','host_delegation_required']:[])])if(Object.hasOwn(facts,key))check(typeof facts[key]==='boolean',`${key} must be boolean`);
 if(facts.authority_blocked)return {route:'needs-user',reason:'Permission, consent, spending, or safety boundary: do not route around it.'};
 const canDelegate=(version===1?facts.local_available:facts.delegate_available) && REASONS.has(facts.delegate_reason) && typeof facts.delegate_detail==='string' && facts.delegate_detail.trim();
 if(version===2 && facts.host_delegation_required)return facts.delegate_available
  ? {route:'delegated-agent',reason:'The host requires a separate authorized task on the selected executor.'}
  : {route:'needs-user',reason:'Host-required delegation cannot fall back to direct execution; the selected executor is unavailable.'};
 if(canDelegate)return {route:version===1?'local-agent':'delegated-agent',reason:facts.delegate_detail};
 if(facts.native_available)return {route:version===1?'chatgpt-native':'owner-tool',reason:'The owning connected tool can complete the task.'};
 if(facts.local_available)return {route:version===1?'chatgpt-local':'direct-local',reason:version===1?'Use Desktop Commander directly; code and complexity alone do not require another agent.':'Use the direct local tool; code and complexity alone do not require another agent.'};
 return {route:'needs-user',reason:'Discover supported tools, complete independent work, then surface only the remaining capability gap.'};
}
function validateReviewContext(review) {
 if(!review || typeof review!=='object' || Array.isArray(review) || review.schema_version!==1)
  throw new Error('Typed review_context is required');
 if(review.kind==='general') {
  check(Object.keys(review).length===2 && Object.hasOwn(review,'kind'),'Invalid general review_context');
  return;
 }
 check(review.kind==='pr-review' && Object.keys(review).length===6 && ['repository','pr','head_sha','acceptance'].every(key=>Object.hasOwn(review,key)),'Invalid PR review_context');
 check(typeof review.repository==='string' && /^[A-Za-z0-9-]{1,39}\/[A-Za-z0-9_.-]{1,100}$/.test(review.repository)
  && Number.isSafeInteger(review.pr) && review.pr>0
  && typeof review.head_sha==='string' && /^[0-9a-f]{40}$/.test(review.head_sha),'Invalid PR review identity');
 const a=review.acceptance;
 check(a && typeof a==='object' && !Array.isArray(a) && Object.keys(a).length===4
  && ['verifier','summary','findings','review_bodies'].every(key=>Object.hasOwn(a,key))
  && ['verifier','summary'].every(key=>typeof a[key]==='string' && a[key].trim() && a[key].length<=2000)
  && Array.isArray(a.findings) && a.findings.length<=100 && Array.isArray(a.review_bodies) && a.review_bodies.length<=20,
  'Independent PR review acceptance evidence required');
}
function validateTaskShape(task,allowHistoricalReturned=false) {
 check(task && typeof task==='object' && !Array.isArray(task),'Task must be an object');
 const historicalReturned=allowHistoricalReturned && task.schema_version===1;
 for (const key of Object.keys(task)) check(TASK_FIELDS.has(key),`Unknown task field: ${key}`);
 check(task.schema_version===(historicalReturned?1:2),'Unsupported task schema_version'); taskId(task.task_id);
 for (const key of ['project','objective','workspace','profile','delegation_detail']) text(task[key],key);
 check(path.isAbsolute(task.workspace),'workspace must be absolute');
 check(REASONS.has(task.delegation_reason),'Invalid delegation_reason');
 check(Array.isArray(task.actions) && task.actions.length>0 && task.actions.every(a=>ACTIONS.has(a)),'Invalid actions');
 check(typeof task.source_write_authorized==='boolean','source_write_authorized must be boolean');
 if (task.actions.some(a=>a!=='read')) check(task.source_write_authorized,'Explicit source write authorization required for edit/test actions');
 check(Array.isArray(task.acceptance_criteria) && task.acceptance_criteria.length>0 && task.acceptance_criteria.length<=20,'Invalid acceptance_criteria');
 task.acceptance_criteria.forEach(c=>text(c,'acceptance criterion',2000));
 check(new Set(task.acceptance_criteria).size===task.acceptance_criteria.length,'Duplicate acceptance criteria');
 check(Array.isArray(task.references) && task.references.length<=30 && task.references.every(r=>typeof r==='string' && r.length<4000),'Invalid references');
 if(historicalReturned)check(!Object.hasOwn(task,'review_context'),'Historical returned task cannot carry review_context');
 else validateReviewContext(task.review_context);
 if (task.parent_run_id!==undefined) text(task.parent_run_id,'parent_run_id',200);
 const serialized=JSON.stringify(task);
 check(serialized.length<50000,'Task packet is too large; provide bounded context');
 check(!/-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|\bsk-(?:proj-|ant-)[A-Za-z0-9_-]{24,}|\bgh[pousr]_[A-Za-z0-9]{30,}|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bBearer\s+[A-Za-z0-9_.=-]{20,}/.test(serialized),'Potential credential in task packet; remove it');
 return structuredClone(task);
}
export function validateTask(task) { return validateTaskShape(task); }
export function cleanEnvironment(env=process.env) {
 return Object.fromEntries(['HOME','PATH','LANG','LC_ALL','TMPDIR','TMP','TEMP','SYSTEMROOT','COMSPEC'].filter(k=>env[k]!==undefined).map(k=>[k,env[k]]));
}
export async function loadPolicy(filename) {
 const raw=JSON.parse(await readFile(filename,'utf8')); const base=path.dirname(path.resolve(filename));
 check(raw.schema_version===1 && typeof raw.policy_version==='string','Unsupported policy version');
 for(const k of Object.keys(raw))check(['schema_version','policy_version','state_dir','workspace_roots','profiles','protected_branches','review_tools'].includes(k),`Unknown policy setting: ${k}`);
 check(Array.isArray(raw.workspace_roots) && raw.workspace_roots.length>0,'workspace_roots required');
 check(raw.profiles && typeof raw.profiles==='object' && !Array.isArray(raw.profiles),'profiles required');
 if(Object.values(raw.profiles).some(p=>p?.sandbox==='workspace-write'))check(Array.isArray(raw.protected_branches)&&raw.protected_branches.length>0&&raw.protected_branches.every(b=>typeof b==='string'&&b.length>0),'Writable profiles require protected_branches');
 if(raw.protected_branches!==undefined)check(Array.isArray(raw.protected_branches)&&raw.protected_branches.every(b=>typeof b==='string'&&b.length>0),'Invalid protected_branches');
 if(raw.review_tools!==undefined)check(raw.review_tools && typeof raw.review_tools==='object' && !Array.isArray(raw.review_tools)
  && Object.keys(raw.review_tools).sort((a,b)=>a.localeCompare(b)).join(',')==='gh,python'
  && Object.values(raw.review_tools).every(v=>typeof v==='string' && path.isAbsolute(v)),
  'review_tools require absolute python and gh executables');
 const roots=await Promise.all(raw.workspace_roots.map(v=>realpath(expand(v,base))));
 const profiles=Object.create(null);
 for (const [name,p] of Object.entries(raw.profiles)) {
  check(['codex','claude','manual'].includes(p.adapter),`Unsupported adapter: ${name}`);
  if(p.adapter==='claude'){
   check(p.sandbox==='read-only'&&typeof p.executable==='string'&&p.executable.trim()&&typeof p.quota_file==='string'&&path.isAbsolute(p.quota_file),`Claude requires read-only access, executable and absolute quota_file: ${name}`);
  }
  check(['read-only','workspace-write'].includes(p.sandbox),`Unsupported sandbox: ${name}`);
  check(Array.isArray(p.actions) && p.actions.length>0 && p.actions.every(a=>ACTIONS.has(a)),`Invalid profile actions: ${name}`);
  check(Number.isInteger(p.max_seconds) && p.max_seconds>=1 && p.max_seconds<=1800,`Invalid max_seconds: ${name}`);
  check(p.sandbox!=='read-only' || p.actions.every(a=>a==='read'),`Read-only profile cannot edit/test: ${name}`);
  check(p.sandbox!=='workspace-write' || p.requires_isolated_worktree===true,`Write profile requires isolated worktree: ${name}`);
  if(p.max_output_bytes!==undefined)check(Number.isInteger(p.max_output_bytes)&&p.max_output_bytes>=1&&p.max_output_bytes<=10*1024*1024,`Invalid max_output_bytes: ${name}`);
  for (const k of Object.keys(p)) check(['adapter','executable','sandbox','actions','max_seconds','max_output_bytes','requires_isolated_worktree','requires_chatgpt_login','description'].includes(k)||(p.adapter==='claude'&&k==='quota_file'),`Unknown profile setting: ${k}`);
  if(p.adapter==='codex')codexAdapter.validateProfile(p,name);
  profiles[name]={...p,...(p.executable?{executable:p.adapter!=='manual'?await canonicalPath(expand(p.executable,base)):expand(p.executable,base)}:{})};
 }
 const review_tools=raw.review_tools?Object.fromEntries(await Promise.all(
  Object.entries(raw.review_tools).map(async ([name,executable])=>[name,await executableIdentity({adapter:'codex',executable})]))):undefined;
 if(review_tools)check(path.basename(review_tools.gh.path)==='gh','review_tools gh executable must be named gh');
 const resolved={...raw,source_path:path.resolve(filename),state_dir:await canonicalPath(expand(raw.state_dir,base)),workspace_roots:roots,profiles,review_tools};
 return {...resolved,config_digest:digest({schema_version:resolved.schema_version,policy_version:resolved.policy_version,state_dir:resolved.state_dir,workspace_roots:roots,profiles,protected_branches:resolved.protected_branches,review_tools})};
}
export async function resolveProfile(policy, task, {historicalReturned=false}={}) {
 validateTaskShape(task,historicalReturned);
 const profile=Object.hasOwn(policy.profiles,task.profile)?policy.profiles[task.profile]:undefined; check(profile,`Unknown profile: ${task.profile}`);
 const workspace=await realpath(task.workspace);
 check(policy.workspace_roots.some(root=>contained(root,workspace)),'workspace is outside allowed roots');
 if(profile.sandbox==='workspace-write')check(!contained(workspace,await canonicalPath(policy.state_dir)),'State directory must be outside a writable worktree');
 if(profile.sandbox==='workspace-write')check(task.source_write_authorized&&task.actions.some(a=>a!=='read'),'Write sandbox requires explicit source write authorization and an edit/test action');
 check(task.actions.every(a=>profile.actions.includes(a)),'Task actions exceed profile');
 const {stdout:top}=await exec('git',['-C',workspace,'rev-parse','--show-toplevel'],{timeout:10000,env:cleanEnvironment()});
 check(await realpath(top.replace(/\r?\n$/,''))===workspace,'workspace must be the repository/worktree root');
 if(profile.requires_isolated_worktree) {
  const {stdout:branch}=await exec('git',['-C',workspace,'branch','--show-current'],{timeout:10000,env:cleanEnvironment()});
  check(branch.replace(/\r?\n$/,'') && !['main','master',...(policy.protected_branches??[])].includes(branch.replace(/\r?\n$/,'')),'Writes require a non-protected feature branch');
  const {stdout:dir}=await exec('git',['-C',workspace,'rev-parse','--git-dir'],{timeout:10000,env:cleanEnvironment()});
  const {stdout:common}=await exec('git',['-C',workspace,'rev-parse','--git-common-dir'],{timeout:10000,env:cleanEnvironment()});
  const {stdout:superproject}=await exec('git',['-C',workspace,'rev-parse','--show-superproject-working-tree'],{timeout:10000,env:cleanEnvironment()});
  check(!superproject.trim() && path.resolve(workspace,dir.replace(/\r?\n$/,''))!==path.resolve(workspace,common.replace(/\r?\n$/,'')),'Writes require an isolated linked worktree, not a submodule');
 }
 return {profile,workspace};
}
export async function workspaceFingerprint(workspace,stateDir) {
 const budget=fingerprintBudget();
 try {
  const options={maxBuffer:4*1024*1024,env:cleanEnvironment(),encoding:'buffer',signal:budget.signal,killSignal:'SIGKILL'};
  const commands=[['rev-parse','HEAD'],['ls-files','--others','--exclude-standard','-z'],['ls-files','--others','--ignored','--exclude-standard','-z'],['rev-parse','--symbolic-full-name','HEAD'],['rev-parse','--absolute-git-dir']];
  const output=await budget.wait(Promise.all(commands.map(a=>exec('git',['-c','core.fsmonitor=false','-c','core.hooksPath=/dev/null','-C',workspace,...a],options).then(r=>r.stdout))));
  budget.metadataBytes(output.reduce((total,item)=>total+item.length,0));
  const state=stateDir && await budget.wait(canonicalPath(stateDir));
  const protectedState=state && contained(workspace,state)?state:null;
  const stateRelative=protectedState && path.relative(workspace,protectedState);
  const excludedState=stateRelative && await budget.wait(exec('git',['-c','core.fsmonitor=false','-c','core.hooksPath=/dev/null','-C',workspace,'check-ignore','-q','--',`${stateRelative}${path.sep}`],options).then(()=>protectedState,error=>{if(error.code===1)return null;throw error;}));
  const gitMetadata=await budget.wait(canonicalPath(path.join(workspace,'.git')));
  const outsideState=name=>!excludedState || !contained(excludedState,path.resolve(workspace,name));
  const ignored=nulPaths(output[2]).filter(outsideState);
  const untracked=nulPaths(output[1]).filter(outsideState);
  check(untracked.length+ignored.length<=512,'Too many untracked or ignored files; use a smaller worktree');
  const emptyDirs=[],directories=[[workspace,'']],scannedDirs=new Set();let visitedEntries=0;
  while(directories.length) {
   const [dir,relative]=directories.pop();let hasEntries=false;
   scannedDirs.add(await budget.wait(realpath(dir)));
   for await(const entry of fingerprintDirectory(dir,budget)) {
    check(++visitedEntries<=100000,'Too many directory entries; use a smaller worktree');
    const name=decodeGitPath(entry.name);
    if(!relative && name==='.git')continue;
    if(!entry.isDirectory()){hasEntries=true;continue;}
    const child=path.join(dir,name);
    if(excludedState && contained(excludedState,child))continue;
    hasEntries=true;
    directories.push([child,path.join(relative,name)]);
   }
   if(relative && !hasEntries)emptyDirs.push(relative);
   check(emptyDirs.length<=512,'Too many empty directories; use a smaller worktree');
  }
  emptyDirs.sort();
  const hashes=[],fingerprintedFiles=new Set(),links=[];
  for(const name of [...untracked,...ignored]) {
   budget.entry();
   const file=path.join(workspace,name),linkInfo=await budget.wait(lstat(file));
   const target=linkInfo.isSymbolicLink()?await budget.wait(readlink(file)):null;
   const resolved=await budget.wait(realpath(file));
   check(contained(workspace,resolved),`Untracked or ignored symlink points outside workspace: ${name}`);
   const info=await budget.wait(stat(file));
   check(info.isFile()&&info.size<=10*1024*1024,`Unsupported untracked or ignored file: ${name}`);
   check(info.nlink===1,`Hard-linked untracked or ignored file: ${name}`);
   if(target!==null)links.push([name,resolved]);
   else fingerprintedFiles.add(resolved);
   hashes.push([name,info.mode&0o111,await budget.wait(hashFile(file,budget)),...(target===null?[]:[target,resolved])]);
  }
  const tracked=[];
  for await(const entry of trackedEntries(workspace,budget)) {
   budget.entry();
   const split=entry.indexOf(9);
   check(split>0,'Malformed tracked Git metadata');
   const mode=entry.subarray(0,split).toString('ascii'),name=decodeGitPath(entry.subarray(split+1));
   check(!mode.startsWith('160000 '),`Submodule worktrees are unsupported: ${name}`);
   const file=path.join(workspace,name);
   let info;try{info=await budget.wait(lstat(file));}catch(error){if(error.code!=='ENOENT')throw error;}
   if(!info){tracked.push([mode,name,'missing']);continue;}
   if(info.isSymbolicLink()) {
    const resolved=await budget.wait(realpath(file));
    check(contained(workspace,resolved),`Tracked symlink points outside workspace: ${name}`);
    links.push([name,resolved]);
    tracked.push([mode,name,'symlink',await budget.wait(readlink(file)),resolved]);
   } else {
    check(info.isFile()&&info.size<=10*1024*1024,`Unsupported tracked file: ${name}`);
    check(info.nlink===1,`Hard-linked tracked file: ${name}`);
    const resolved=await budget.wait(realpath(file));
    check(contained(workspace,resolved),`Tracked file points outside workspace: ${name}`);
    fingerprintedFiles.add(resolved);
    tracked.push([mode,name,info.mode&0o111,await budget.wait(hashFile(file,budget))]);
   }
  }
  // A directory alias is allowed only when its canonical tree was separately
  // visited and every descendant is a regular file whose bytes were hashed.
  // Successful canonical validations are shared by every alias and still
  // consume the same aggregate budget as all other fingerprint work.
  const coveredDirectories=new Set();
  async function coveredDirectory(target) {
   if(coveredDirectories.has(target))return true;
   if(!scannedDirs.has(target) || (protectedState && contained(target,protectedState)) || contained(target,gitMetadata))return false;
   const pending=[target],validated=[];
   while(pending.length) {
    const dir=pending.pop();
    if(coveredDirectories.has(dir))continue;
    if(!scannedDirs.has(dir))return false;
    validated.push(dir);
    for await(const entry of fingerprintDirectory(dir,budget)) {
     const child=path.join(dir,decodeGitPath(entry.name));
     if((protectedState && (contained(protectedState,child) || contained(child,protectedState))) || contained(gitMetadata,child))return false;
     if(entry.isDirectory())pending.push(child);
     else if(!entry.isFile() || !fingerprintedFiles.has(child))return false;
    }
   }
   for(const dir of validated)coveredDirectories.add(dir);
   return true;
  }
  for(const [name,resolved] of links) {
   const safeTarget=(!protectedState || !contained(protectedState,resolved)) && !contained(gitMetadata,resolved);
   const type=await budget.wait(stat(resolved));
   const covered=type.isFile()?fingerprintedFiles.has(resolved):type.isDirectory() && await coveredDirectory(resolved);
   check(safeTarget && covered,`Symlink target is excluded or not independently fingerprinted: ${name}`);
  }
  const head=output[0].toString('ascii').trim(),ref=output[3].toString('base64'),gitDir=output[4].toString('base64');
  budget.check();const result={head,digest:digest({head,ref,gitDir,tracked,untracked:hashes,emptyDirs})};budget.check();return result;
 } catch(error) {budget.check();throw error;}
 finally {budget.close();}
}
export async function doctorProfile(profile, expectedIdentity) {
 if(profile.adapter==='claude') {
  // Recheck the approved bytes before invoking Claude, as the Codex adapter does.
  const executable=await codexAdapter.executableIdentity(profile);
  if(expectedIdentity && (executable.path!==expectedIdentity.path || executable.sha256!==expectedIdentity.sha256))
   throw new Error('Prepared executable changed; prepare a new handoff');
  return {...await doctorClaude({...profile,executable:executable.path},exec,cleanEnvironment()),...await processSupervisor.doctor(profile,exec,cleanEnvironment)};
 }
 check(profile.adapter==='codex','This profile is handoff-only; no validated launch adapter');
 const adapter=await codexAdapter.doctor(profile,exec,cleanEnvironment,expectedIdentity);
 return {...adapter,...await processSupervisor.doctor(profile,exec,cleanEnvironment)};
}
