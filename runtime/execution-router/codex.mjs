import { access, realpath, stat } from 'node:fs/promises';
import { constants, createReadStream, fstatSync, writeSync } from 'node:fs';
import os from 'node:os';
import { createHash } from 'node:crypto';
import { spawn } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const modulePath=fileURLToPath(import.meta.url);
const unsharePath='/usr/bin/unshare';
const namespaceFlags=['--user','--map-current-user','--pid','--fork','--kill-child=SIGKILL','--mount-proc'];

async function fileIdentity(filename,{executable=false}={}) {
 const resolved=await realpath(filename),info=await stat(resolved);
 if(!info.isFile())throw new Error(`Process supervisor dependency is not a regular file: ${filename}`);
 if(executable)await access(resolved,constants.X_OK);
 const hash=createHash('sha256');
 for await(const chunk of createReadStream(resolved))hash.update(chunk);
 return {path:resolved,sha256:hash.digest('hex')};
}

// Only the explicitly validated Codex profile has a launcher. Manual profiles
// remain handoff-only and never acquire an implicit executable.
export const codexAdapter = Object.freeze({
 validateProfile(profile, name) {
  if(profile.requires_chatgpt_login!==true)throw new Error(`Codex requires subscription login: ${name}`);
  if(typeof profile.executable!=='string' || !profile.executable.trim() || profile.executable.length>4096)throw new Error(`Invalid executable for Codex profile ${name}`);
 },
 async executableIdentity(profile) {
  const filename=await realpath(profile.executable),info=await stat(filename);
  if(!info.isFile())throw new Error('Codex executable is not a regular file');
  await access(filename,constants.X_OK);
  const hash=createHash('sha256');
  for await(const chunk of createReadStream(filename))hash.update(chunk);
  return {path:filename,sha256:hash.digest('hex')};
 },
 async doctor(profile, exec, cleanEnvironment) {
  const options={timeout:15000,maxBuffer:1024*1024,env:cleanEnvironment()};
  const {stdout:help}=await exec(profile.executable,['exec','--help'],options);
  for(const flag of ['--ignore-user-config','--sandbox','--json','--ephemeral','--output-last-message'])if(!help.includes(flag))throw new Error(`Installed Codex lacks required flag ${flag}`);
  const {stdout,stderr}=await exec(profile.executable,['login','status'],options);
  if(!/Logged in using ChatGPT/i.test(stdout+'\n'+stderr))throw new Error('ChatGPT subscription login required; no API-key fallback');
  return {adapter:'codex',login:'ChatGPT',required_flags:true,sandbox:profile.sandbox};
 },
 launchArgs(profile, workspace, finalPath) {
  return ['exec','--ignore-user-config','--sandbox',profile.sandbox,'--ephemeral','--json','--color','never','-c','approval_policy="never"','-c','sandbox_workspace_write.network_access=false','--cd',workspace,'--output-last-message',finalPath,'-'];
 }
});

const NAMESPACE='linux-user-pid-namespace',PROCESS_GROUP='posix-process-group',STATUS_FD=3,STATUS_FLAG='--status-fd';

// Linux contains every descendant in a fresh user/PID namespace. Other POSIX
// hosts (macOS) keep the owned process-group supervisor: a child that calls
// setsid can leave that group, which is the documented residual risk there.
export const processSupervisor=Object.freeze({
 async identity(profile) {
  if(profile.adapter==='manual'||process.platform==='win32')return null;
  if(process.platform!=='linux')return {kind:PROCESS_GROUP};
  const [launcher,runtime,init]=await Promise.all([
   fileIdentity(unsharePath,{executable:true}),
   fileIdentity(process.execPath,{executable:true}),
   fileIdentity(modulePath),
  ]);
  return {kind:NAMESPACE,launcher,runtime,init};
 },
 // statusChannel asks the PID 1 helper to report a signal-terminated child on
 // inherited file descriptor 3; the approved executable never receives it.
 launch(identity,executable,args,{statusChannel=false}={}) {
  if(identity?.kind===PROCESS_GROUP)return {path:executable,args:[...args],statusChannel:false};
  if(identity?.kind!==NAMESPACE)throw new Error('Validated process supervisor required');
  return {path:identity.launcher.path,args:[...namespaceFlags,'--',identity.runtime.path,identity.init.path,...(statusChannel?[STATUS_FLAG]:[]),executable,...args],statusChannel};
 },
 // Decode the helper's report into the child's original termination signal.
 terminationSignal(report) {
  try{const {signal}=JSON.parse(report);return typeof signal==='string'&&Object.hasOwn(os.constants.signals,signal)?signal:null;}catch{return null;}
 },
 async doctor(profile,exec,cleanEnvironment) {
  const identity=await this.identity(profile);
  if(identity?.kind===PROCESS_GROUP)return {process_supervision:PROCESS_GROUP,detached_descendants:'new-session-not-contained'};
  if(identity?.kind!==NAMESPACE)throw new Error('Automatic process supervision is unavailable on this host; use a manual handoff');
  const probe=this.launch(identity,identity.runtime.path,['-e','process.exit(process.pid>1?0:1)']);
  await exec(probe.path,probe.args,{timeout:15000,maxBuffer:1024*1024,env:cleanEnvironment()});
  return {process_supervision:NAMESPACE,detached_descendants:'kernel-terminated'};
 },
});

// Node cannot wait for processes it did not spawn, so orphans adopted by this
// PID 1 stay zombies until the namespace ends (bounded by max_seconds).
function namespaceInit() {
 if(process.platform!=='linux'||process.pid!==1)throw new Error('Process supervisor must be PID 1 in a Linux PID namespace');
 let argv=process.argv.slice(2),statusFd=null;
 if(argv[0]===STATUS_FLAG){argv=argv.slice(1);try{const info=fstatSync(STATUS_FD);if(info.isFIFO()||info.isSocket())statusFd=STATUS_FD;}catch{statusFd=null;}}
 const [command,...args]=argv;
 if(!command||!path.isAbsolute(command))throw new Error('Process supervisor requires an absolute executable path');
 const child=spawn(command,args,{cwd:process.cwd(),env:process.env,shell:false,stdio:['inherit','inherit','inherit','ignore']});
 const terminate=signal=>process.exit(128+os.constants.signals[signal]);
 process.once('SIGTERM',()=>terminate('SIGTERM'));process.once('SIGINT',()=>terminate('SIGINT'));
 child.once('error',error=>{console.error(error.message);process.exit(127);});
 child.once('exit',(code,signal)=>{
  if(code!==null)process.exit(code);
  // PID 1 cannot re-raise a default-action signal on itself, so report it.
  if(statusFd!==null){try{writeSync(statusFd,`${JSON.stringify({signal})}\n`);}catch{/* status is advisory */}}
  process.exit(128+(os.constants.signals[signal]??0));
 });
}

if(process.argv[1]&&path.resolve(process.argv[1])===path.resolve(modulePath))namespaceInit();
