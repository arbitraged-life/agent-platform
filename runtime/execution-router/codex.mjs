import { access, lstat, open, realpath, stat } from 'node:fs/promises';
import { constants } from 'node:fs';
import { createHash } from 'node:crypto';
import path from 'node:path';

function controllerUid() {
 const uid=process.geteuid?.();
 if(!Number.isInteger(uid))throw new Error('Executable ownership checks require a POSIX user identity');
 return uid;
}
function assertTrustedOwner(info, label, uid) {
 if(info.uid!==0 && info.uid!==uid)throw new Error(`${label} must be owned by the controller or root`);
}
async function assertTrustedExecutablePath(filename, fileInfo) {
 const uid=controllerUid();
 assertTrustedOwner(fileInfo,'Executable',uid);
 if((fileInfo.mode&0o022)!==0)throw new Error('Executable is writable by group or other users');
 // Privilege-changing bits would run the child as another identity than the
 // controller whose sandbox and approval the run is bound to.
 if((fileInfo.mode&0o6000)!==0)throw new Error('Executable has set-user-ID or set-group-ID bits');
 let ancestor=path.dirname(filename);
 for(;;) {
  const info=await lstat(ancestor);
  if(!info.isDirectory())throw new Error(`Executable ancestor is not a directory: ${ancestor}`);
  assertTrustedOwner(info,`Executable ancestor ${ancestor}`,uid);
  // A root-owned sticky directory such as /tmp prevents other users from
  // replacing the controller-owned child entry despite its public write bit.
  if((info.mode&0o022)!==0 && !(info.uid===0 && (info.mode&0o1000)!==0))
   throw new Error(`Executable ancestor is writable by group or other users: ${ancestor}`);
  const parent=path.dirname(ancestor);
  if(parent===ancestor)break;
  ancestor=parent;
 }
}
function sameFile(before, after) {
 return before.dev===after.dev && before.ino===after.ino && before.size===after.size
  && before.mtimeMs===after.mtimeMs && before.ctimeMs===after.ctimeMs;
}
async function identity(profile) {
 const filename=await realpath(profile.executable);
 // Reject FIFOs and other special files before opening, and open nonblocking,
 // so a misconfigured path fails closed instead of hanging policy loading.
 if(!(await stat(filename)).isFile())throw new Error('Codex executable is not a regular file');
 const handle=await open(filename,constants.O_RDONLY|constants.O_NONBLOCK);
 try {
  const before=await handle.stat();
  if(!before.isFile())throw new Error('Codex executable is not a regular file');
  await access(filename,constants.X_OK);
  await assertTrustedExecutablePath(filename,before);
  const hash=createHash('sha256'),buffer=Buffer.allocUnsafe(64*1024);
  let position=0;
  for(;;) {
   const {bytesRead}=await handle.read(buffer,0,buffer.length,position);
   if(bytesRead===0)break;
   hash.update(buffer.subarray(0,bytesRead));position+=bytesRead;
  }
  const after=await handle.stat(),current=await stat(filename);
  if(!sameFile(before,after) || current.dev!==after.dev || current.ino!==after.ino)
   throw new Error('Executable changed while its identity was measured');
  return {path:filename,sha256:hash.digest('hex')};
 } finally {await handle.close();}
}

// Only the explicitly validated Codex profile has a launcher. Manual profiles
// remain handoff-only and never acquire an implicit executable.
export const codexAdapter = Object.freeze({
 validateProfile(profile, name) {
  if(profile.requires_chatgpt_login!==true)throw new Error(`Codex requires subscription login: ${name}`);
  if(typeof profile.executable!=='string' || !profile.executable.trim() || profile.executable.length>4096)throw new Error(`Invalid executable for Codex profile ${name}`);
 },
 executableIdentity:identity,
 async doctor(profile, exec, cleanEnvironment, expectedIdentity) {
  const executable=await identity(profile);
  if(expectedIdentity && (executable.path!==expectedIdentity.path || executable.sha256!==expectedIdentity.sha256))
   throw new Error('Prepared executable changed; prepare a new handoff');
  const options={timeout:15000,maxBuffer:1024*1024,env:cleanEnvironment()};
  const {stdout:help}=await exec(executable.path,['exec','--help'],options);
  for(const flag of ['--ignore-user-config','--sandbox','--json','--ephemeral','--output-last-message'])if(!help.includes(flag))throw new Error(`Installed Codex lacks required flag ${flag}`);
  const {stdout,stderr}=await exec(executable.path,['login','status'],options);
  if(!/Logged in using ChatGPT/i.test(stdout+'\n'+stderr))throw new Error('ChatGPT subscription login required; no API-key fallback');
  return {adapter:'codex',login:'ChatGPT',required_flags:true,sandbox:profile.sandbox};
 },
 launchArgs(profile, workspace, finalPath) {
  return ['exec','--ignore-user-config','--sandbox',profile.sandbox,'--ephemeral','--json','--color','never','-c','approval_policy="never"','-c','sandbox_workspace_write.network_access=false','--cd',workspace,'--output-last-message',finalPath,'-'];
 }
});
