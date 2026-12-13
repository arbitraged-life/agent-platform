import { access, realpath, stat } from 'node:fs/promises';
import { constants, createReadStream } from 'node:fs';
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
function requireLinux() {
 if(process.platform!=='linux')throw new Error('Automatic process containment requires Linux PID namespaces; use a manual handoff');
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

export const processSupervisor=Object.freeze({
 async identity(profile) {
  if(profile.adapter==='manual')return null;
  requireLinux();
  const [launcher,runtime,init]=await Promise.all([
   fileIdentity(unsharePath,{executable:true}),
   fileIdentity(process.execPath,{executable:true}),
   fileIdentity(modulePath),
  ]);
  return {kind:'linux-user-pid-namespace',launcher,runtime,init};
 },
 launch(identity,executable,args) {
  if(identity?.kind!=='linux-user-pid-namespace')throw new Error('Validated Linux PID namespace supervisor required');
  return {path:identity.launcher.path,args:[...namespaceFlags,'--',identity.runtime.path,identity.init.path,executable,...args]};
 },
 async doctor(profile,exec,cleanEnvironment) {
  const identity=await this.identity(profile);
  const probe=this.launch(identity,identity.runtime.path,['-e','process.exit(process.pid>1?0:1)']);
  await exec(probe.path,probe.args,{timeout:15000,maxBuffer:1024*1024,env:cleanEnvironment()});
  return {process_supervision:'linux-user-pid-namespace',detached_descendants:'kernel-terminated'};
 },
});

function namespaceInit() {
 if(process.platform!=='linux'||process.pid!==1)throw new Error('Process supervisor must be PID 1 in a Linux PID namespace');
 const [command,...args]=process.argv.slice(2);
 if(!command||!path.isAbsolute(command))throw new Error('Process supervisor requires an absolute executable path');
 const child=spawn(command,args,{cwd:process.cwd(),env:process.env,shell:false,stdio:'inherit'});
 const terminate=signal=>process.exit(signal==='SIGINT'?130:143);
 process.once('SIGTERM',()=>terminate('SIGTERM'));process.once('SIGINT',()=>terminate('SIGINT'));
 child.once('error',error=>{console.error(error.message);process.exit(127);});
 child.once('exit',(code,signal)=>{
  const signalExit={SIGHUP:129,SIGINT:130,SIGQUIT:131,SIGABRT:134,SIGKILL:137,SIGALRM:142,SIGTERM:143};
  process.exit(code??signalExit[signal]??1);
 });
}

if(process.argv[1]&&path.resolve(process.argv[1])===path.resolve(modulePath))namespaceInit();
