import { open, readFile, realpath, writeFile } from 'node:fs/promises';
import { constants } from 'node:fs';
import path from 'node:path';

const restricted=['--restricted','--safe-mode','--strict-mcp-config'];
export const claudeArgs=[...restricted,'--print','--model','sonnet','--no-session-persistence','--permission-mode','dontAsk','--tools','Read,Glob,Grep','--output-format','json'];

export function claudeEnvironment(clean) {
 const identity=Object.fromEntries(['USER','LOGNAME'].filter(key=>typeof process.env[key]==='string').map(key=>[key,process.env[key]]));
 return {...clean,...identity};
}

// exec is the caller's promisified execFile; argv is passed without a shell.
export async function doctorClaude(profile,exec,clean) {
 const options={env:claudeEnvironment(clean),cwd:path.dirname(profile.executable),timeout:15000,maxBuffer:1024*1024};
 try {
  const {stdout:help}=await exec(profile.executable,['--help'],options);
  const flags=new Set(help.match(/--[a-z][a-z0-9-]*/g)??[]);
  if(claudeArgs.some(arg=>arg.startsWith('--')&&!flags.has(arg)))throw new Error();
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
  const relative=path.relative(await realpath(workspace),resolved);
  if(relative===''||(!path.isAbsolute(relative)&&relative!=='..'&&!relative.startsWith('..'+path.sep)))throw new Error();
  file=await open(resolved,constants.O_RDONLY|constants.O_NOFOLLOW|constants.O_NONBLOCK);
  const info=await file.stat();
  if(!info.isFile()||info.size>4096||info.uid!==process.getuid()||(info.mode&0o022))throw new Error();
  snapshot=JSON.parse(await file.readFile('utf8'));
 }catch {throw new Error('Claude quota unavailable');}
 finally {await file?.close();}
 const observed=snapshot?.observed_at;
 const iso=/^\d{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d+)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/;
 if(typeof observed!=='string'||!iso.test(observed))throw new Error('Claude quota timestamp must be ISO date-time with timezone');
 const calendarDate=new Date(observed.slice(0,10)+'T00:00:00Z');
 if(!Number.isFinite(calendarDate.getTime())||calendarDate.toISOString().slice(0,10)!==observed.slice(0,10))throw new Error('Claude quota timestamp has invalid calendar date');
 const age=Date.now()-Date.parse(observed),used=snapshot?.used_percent;
 if(snapshot?.provider!=='claude'||typeof snapshot.observed_at!=='string'||!(age>=0&&age<300000)||!Number.isFinite(used)||used<0||used>=95)throw new Error('Claude quota stale, invalid or exhausted');
}

export async function saveClaudeResult(dir,finalPath) {
 const output=await readFile(path.join(dir,'stdout.jsonl'),'utf8');
 let response;
 try{response=JSON.parse(output);}catch{throw new Error('Claude output is not valid JSON');}
 if(response?.type!=='result'||response.subtype!=='success'||response.is_error!==false||typeof response.result!=='string'||!response.result.trim())throw new Error('Claude did not return a successful result');
 await writeFile(finalPath,response.result,{flag:'wx',mode:0o600});
}
