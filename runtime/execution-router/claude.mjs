import { open, readFile, realpath, writeFile } from 'node:fs/promises';
import { constants } from 'node:fs';
import path from 'node:path';

const restricted=['--restricted','--safe-mode','--strict-mcp-config'];
export const claudeArgs=[...restricted,'--print','--model','sonnet','--no-session-persistence','--permission-mode','dontAsk','--tools','Read,Glob,Grep','--output-format','json'];

export function claudeEnvironment(clean) {
 return {...clean,USER:process.env.USER,LOGNAME:process.env.LOGNAME};
}

export async function doctorClaude(profile,exec,clean) {
 const options={env:claudeEnvironment(clean),cwd:path.dirname(profile.executable),timeout:15000,maxBuffer:1024*1024};
 try {
  const {stdout:help}=await exec(profile.executable,['--help'],options);
  if(claudeArgs.some(arg=>arg.startsWith('--')&&!help.includes(arg)))throw new Error();
  const {stdout}=await exec(profile.executable,[...restricted,'auth','status','--json'],options);
  const auth=JSON.parse(stdout);
  if(auth.loggedIn!==true||auth.authMethod!=='claude.ai'||auth.apiProvider!=='firstParty'||auth.subscriptionType!=='pro'||auth.apiKeySource!=null)throw new Error();
 } catch {throw new Error('Restricted Claude Code and first-party Claude Pro subscription login required; no API fallback');}
 return {adapter:'claude',login:'Claude Pro',required_flags:true,sandbox:profile.sandbox};
}

export async function requireClaudeQuota(filename,workspace) {
 let snapshot,file;
 try {
  const resolved=await realpath(filename);
  if(resolved!==filename||resolved.startsWith(workspace+path.sep))throw new Error();
  file=await open(filename,constants.O_RDONLY|constants.O_NOFOLLOW|constants.O_NONBLOCK);
  const info=await file.stat();
  if(!info.isFile()||info.size>4096||info.uid!==process.getuid()||(info.mode&0o022))throw new Error();
  snapshot=JSON.parse(await file.readFile('utf8'));
 }catch {throw new Error('Claude quota unavailable');}
 finally {await file?.close();}
 const age=Date.now()-Date.parse(snapshot?.observed_at),used=snapshot?.used_percent;
 if(snapshot?.provider!=='claude'||typeof snapshot.observed_at!=='string'||!(age>=0&&age<300000)||!Number.isFinite(used)||used<0||used>=95)throw new Error('Claude quota stale, invalid or exhausted');
}

export async function saveClaudeResult(dir,finalPath) {
 const response=JSON.parse(await readFile(path.join(dir,'stdout.jsonl'),'utf8'));
 if(response.type!=='result'||response.subtype!=='success'||response.is_error!==false||typeof response.result!=='string'||!response.result.trim())throw new Error('Claude did not return a successful result');
 await writeFile(finalPath,response.result,{flag:'wx',mode:0o600});
}
