import test, { after } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, mkdir, rm, rmdir, writeFile, readFile, chmod, symlink, unlink, link, realpath } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { execFile, execFileSync } from 'node:child_process';
import { promisify } from 'node:util';
import { routeTask, validateTask, loadPolicy, resolveProfile, cleanEnvironment, digest, doctorProfile, executableIdentity, VERSION } from '../../runtime/execution-router/policy.mjs';
import { prepare, runPrepared, inspect, requestCancel, acceptResult } from '../../runtime/execution-router/dispatch.mjs';
import { claudeEnvironment, doctorClaude, requireClaudeQuota } from '../../runtime/execution-router/claude.mjs';
// Fixture subprocesses use execFile with argv, never a shell.
import { processSupervisor } from '../../runtime/execution-router/codex.mjs';
const exec = promisify(execFile);
const fixtureRoots=new Set();
after(async()=>Promise.all([...fixtureRoots].map(root=>rm(root,{recursive:true,force:true}))));
// Linux launches require unprivileged user/PID namespaces; hosts without them
// fall back to manual handoff, so launch tests skip there with the reason.
const namespaceSupport=process.platform==='linux'&&await exec('/usr/bin/unshare',['--user','--map-current-user','--pid','--fork','--kill-child=SIGKILL','--mount-proc','--',process.execPath,'-e','process.exit(process.pid===1?0:1)'],{timeout:15000}).then(()=>true,()=>false);
const launchSkip=process.platform==='linux'&&!namespaceSupport?'Linux unprivileged user/PID namespaces are unavailable on this host; automatic launch is blocked in favor of manual handoff':false;
const namespaceOnly=namespaceSupport?false:'requires Linux user/PID namespace containment; other hosts use the process-group supervisor';
const NAMESPACE_KIND='linux-user-pid-namespace';
const packet = (workspace, overrides={}) => ({ schema_version:2, task_id:'router-test', project:'AGENT', objective:'Inspect the fixture without changes.', workspace, profile:'codex-readonly', actions:['read'], source_write_authorized:false, delegation_reason:'execution-lifecycle', delegation_detail:'Independent bounded repository loop is needed.', acceptance_criteria:['Report the fixture result.'], references:[], review_context:{schema_version:1,kind:'general'}, ...overrides });
// Descendant fixture code is constant per mode; paths arrive as argv so no
// runtime value is spliced into generated code.
const descendantCode=mode=>`const fs=require("node:fs");const [marker,started]=process.argv.slice(1);setTimeout(()=>fs.writeFileSync(marker,"escaped"),${mode==='stubborn-orphan'?3000:800});${mode==='stubborn-orphan'?'process.on("SIGTERM",()=>{});process.send("ready");':mode==='session-orphan'?'fs.writeFileSync(started,"started");process.send("ready");':''}`;
async function fixture(mode='success') {
 const root=await mkdtemp(path.join(tmpdir(),'execution-router-'));
 fixtureRoots.add(root);
 const workspace=path.join(root,'repo'); await mkdir(workspace);
 await exec('git',['init','-q',workspace]);
 await exec('git',['-C',workspace,'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','--allow-empty','-qm','fixture']);
 const bin=path.join(root,'codex');
 await writeFile(bin,`#!/usr/bin/env node\nconst args=process.argv.slice(2);\nif(args.includes('--help')) { ${mode==='slow-doctor'?'setTimeout(()=>{console.log("--ignore-user-config --sandbox --json --ephemeral --output-last-message");process.exit(0);},1200);':'console.log("--ignore-user-config --sandbox --json --ephemeral --output-last-message");process.exit(0);'} }\nif(args.includes('status')) { console.log('Logged in using ChatGPT'); process.exit(0); }\nlet prompt='';process.stdin.on('data',d=>prompt+=d);process.stdin.on('end',async()=>{\nconst fs=await import('node:fs/promises');\nconst i=args.indexOf('--output-last-message');\nif(i>=0) await fs.writeFile(args[i+1],${mode==='final-loud'?"'x'.repeat(500)":"JSON.stringify({summary:'fixture return',prompt_received:prompt.includes('router-test')})"});\nconsole.log(JSON.stringify({type:'fixture',shell:false,args}));\n${mode==='slow'?'setTimeout(()=>process.exit(0),60000);':mode==='poll-race'?'setTimeout(()=>process.exit(0),450);':mode==='fail'?'process.exit(7);':mode==='loud'?'console.log("x".repeat(1000));process.exit(0);':['orphan','stubborn-orphan','session-orphan'].includes(mode)?`const {spawn}=await import('node:child_process');const {dirname,join}=await import('node:path');const dir=dirname(process.argv[1]);const descendant=spawn(process.execPath,['-e','${descendantCode(mode)}',join(dir,'orphan-marker'),join(dir,'orphan-started')],{detached:${mode==='session-orphan'},stdio:${mode==='orphan'?"'ignore'":"['ignore','ignore','ignore','ipc']"}});${mode==='orphan'?'process.exit(0);':"descendant.once('message',()=>process.exit(0));"}`:mode==='self-signal'?"process.kill(process.pid,'SIGUSR2');setTimeout(()=>process.exit(0),5000);":'process.exit(0);'}\n});\n`); await chmod(bin,0o700);
 const policyPath=path.join(root,'policy.json');
 const data={schema_version:1,policy_version:'1.0.0',state_dir:path.join(root,'state'),workspace_roots:[workspace],profiles:{'codex-readonly':{adapter:'codex',executable:bin,sandbox:'read-only',actions:['read'],max_seconds:mode==='slow'?1:10,requires_isolated_worktree:false,requires_chatgpt_login:true}}};
 await writeFile(policyPath,JSON.stringify(data));
 return {root,workspace,policyPath,data,policy:await loadPolicy(policyPath)};
}
async function claudeFixture(result={type:'result',subtype:'success',is_error:false,result:'review complete'},output=JSON.stringify(result)) {
 const f=await fixture(),bin=path.join(f.root,'claude'),quota=path.join(await realpath(f.root),'usage.json');
 const profile={adapter:'claude',executable:bin,quota_file:quota,sandbox:'read-only',actions:['read'],max_seconds:10};
 f.data.profiles.specialist=profile;
 await writeFile(f.policyPath,JSON.stringify(f.data));
 await writeFile(bin,`#!/usr/bin/env node
 const args=process.argv.slice(2),fs=require('node:fs');
 if(args.includes('--help'))console.log('--restricted --safe-mode --strict-mcp-config --no-session-persistence --tools --permission-mode --output-format --model --print');
 else if(args.includes('auth'))console.log(JSON.stringify({loggedIn:true,authMethod:fs.existsSync('bad-login')?'api_key':'claude.ai',apiProvider:'firstParty',subscriptionType:'pro'}));
 else {
  const expected=['--restricted','--safe-mode','--strict-mcp-config','--print','--model','sonnet','--no-session-persistence','--permission-mode','dontAsk','--tools','Read,Glob,Grep','--output-format','json'];
  if(JSON.stringify(args)!==JSON.stringify(expected)||['ANTHROPIC_API_KEY','ANTHROPIC_AUTH_TOKEN','CLAUDE_API_KEY'].some(key=>process.env[key]!==undefined))process.exit(2);
  console.log(${JSON.stringify(output)});
 }`,{mode:0o700});
 return {...f,quota,policy:await loadPolicy(f.policyPath)};
}
test('Claude Pro requires approval, current quota and first-party login before restricted dispatch',async()=>{
 const f=await claudeFixture(),{policy,quota}=f,p=await prepare(policy,packet(f.workspace,{profile:'specialist'}));
 const launch=()=>runPrepared(policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'fixture approval'});
 await assert.rejects(()=>runPrepared(policy,'router-test'),/Explicit approval/);
 const usage=(age,used)=>writeFile(quota,JSON.stringify({provider:'claude',observed_at:new Date(Date.now()-age).toISOString(),used_percent:used}));
 await usage(600000,10);await assert.rejects(launch,/quota/);
 await usage(0,95);await assert.rejects(launch,/quota/);
 await usage(0,25);
 await writeFile(path.join(f.root,'bad-login'),'');
 await assert.rejects(launch,/subscription/);
 await unlink(path.join(f.root,'bad-login'));
 assert.equal((await launch()).status,'returned');
 assert.equal(await readFile(path.join(path.dirname(p.handoff_path),'agent-final.txt'),'utf8'),'review complete');
});
test('Claude quota canonicalizes external paths and rejects workspace paths including root',async()=>{
 const f=await fixture(),root=await realpath(f.root),workspace=await realpath(f.workspace);
 const quota=path.join(root,'usage.json');
 await writeFile(quota,JSON.stringify({provider:'claude',observed_at:new Date().toISOString(),used_percent:25}),{mode:0o600});
 await mkdir(path.join(root,'alias'));
 await symlink(root,path.join(root,'linked'));
 await requireClaudeQuota(path.join(root,'linked','usage.json'),workspace);
 await requireClaudeQuota(root+'/alias/../usage.json',workspace);
 await requireClaudeQuota(quota,workspace);
 await assert.rejects(()=>requireClaudeQuota(quota,path.parse(workspace).root),/quota unavailable/);
 const inside=path.join(workspace,'usage.json');
 await writeFile(inside,await readFile(quota),{mode:0o600});
 await assert.rejects(()=>requireClaudeQuota(inside,workspace),/quota unavailable/);
 const linkPath=path.join(root,'inside-link.json');
 await symlink(inside,linkPath);
 await assert.rejects(()=>requireClaudeQuota(linkPath,workspace),/quota unavailable/);
 await chmod(quota,0o666);
 await assert.rejects(()=>requireClaudeQuota(quota,workspace),/quota unavailable/);
});
test('Claude quota rejects non-ISO and invalid calendar timestamps',async()=>{
 const f=await fixture(),quota=path.join(await realpath(f.root),'usage.json'),workspace=await realpath(f.workspace);
 const check=async observed_at=>{
  await writeFile(quota,JSON.stringify({provider:'claude',observed_at,used_percent:25}),{mode:0o600});
  return requireClaudeQuota(quota,workspace);
 };
 await check(new Date().toISOString());
 await check(new Date().toISOString().replace('Z','+00:00'));
 await assert.rejects(()=>check(new Date().toUTCString()),/timestamp/);
 await assert.rejects(()=>check(new Date().toISOString().slice(0,-1)),/timestamp/);
 await assert.rejects(()=>check('2026-02-30T00:00:00Z'),/calendar date/);
 await assert.rejects(()=>check('2026-12-13T24:00:00Z'),/timestamp/);
});
test('Claude doctor rejects flag prefixes instead of treating them as capabilities',async()=>{
 const profile={executable:'/fixture/claude',sandbox:'read-only'};
 const help='--restricted --safe-mode --strict-mcp-config --print --model --no-session-persistence --permission-mode --tools --output-format';
 const auth={loggedIn:true,authMethod:'claude.ai',apiProvider:'firstParty',subscriptionType:'pro'};
 for(const flag of help.split(' ')){
  let calls=0;
  await assert.rejects(()=>doctorClaude(profile,async()=>{calls++;return {stdout:help.replace(flag,flag+'-unsupported')};},{}),/Restricted Claude/);
  assert.equal(calls,1);
 }
 const calls=[];
 await doctorClaude(profile,async(_file,args)=>{calls.push(args);return {stdout:args.includes('--help')?help:JSON.stringify(auth)};},{});
 assert.deepEqual(calls,[['--help'],['--restricted','--safe-mode','--strict-mcp-config','auth','status','--json']]);
});
test('Claude environment drops all inherited Anthropic credential variants',()=>{
 const clean=cleanEnvironment({PATH:'/usr/bin',ANTHROPIC_API_KEY:'fixture-api',ANTHROPIC_AUTH_TOKEN:'fixture-token',CLAUDE_API_KEY:'fixture-key'});
 const env=claudeEnvironment(clean);
 for(const key of ['ANTHROPIC_API_KEY','ANTHROPIC_AUTH_TOKEN','CLAUDE_API_KEY'])assert.equal(Object.hasOwn(env,key),false);
});
test('Claude environment omits unset login identity variables',()=>{
 const saved={USER:process.env.USER,LOGNAME:process.env.LOGNAME};
 delete process.env.USER;delete process.env.LOGNAME;
 try{const env=claudeEnvironment({PATH:'/usr/bin'});assert.equal(Object.hasOwn(env,'USER'),false);assert.equal(Object.hasOwn(env,'LOGNAME'),false);}
 finally{for(const [key,value] of Object.entries(saved))if(value!==undefined)process.env[key]=value;}
});
for(const [output,error] of [
 [JSON.stringify({type:'result',subtype:'error',is_error:true,result:'provider failed'}),'Claude did not return a successful result'],
 ['null','Claude did not return a successful result'],
 ['invalid-output-fixture','Claude output is not valid JSON'],
])test('Claude result failure retains a safe cause: '+output,async()=>{
 const f=await claudeFixture(undefined,output);
 await writeFile(f.quota,JSON.stringify({provider:'claude',observed_at:new Date().toISOString(),used_percent:25}),{mode:0o600});
 const p=await prepare(f.policy,packet(f.workspace,{profile:'specialist'}));
 const result=await runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'fixture approval'});
 assert.equal(result.status,'failed');
 assert.equal(result.error,error);
 const state=await inspect(f.policy,'router-test');
 assert.equal(state.error,result.error);
 assert.equal(state.verified,false);
});
test('owner-native capability wins over unnecessary delegation',()=>assert.equal(routeTask({native_available:true,local_available:true}).route,'chatgpt-native'));
test('local files use Desktop Commander directly',()=>assert.equal(routeTask({local_available:true}).route,'chatgpt-local'));
test('complexity alone does not create a handoff',()=>assert.equal(routeTask({local_available:true,complexity:'high'}).route,'chatgpt-local'));
test('concrete lifecycle advantage allows local delegation',()=>assert.equal(routeTask({local_available:true,delegate_reason:'execution-lifecycle',delegate_detail:'Need resumable independent loop'}).route,'local-agent'));
test('missing permission blocks instead of rerouting',()=>assert.equal(routeTask({native_available:true,local_available:true,authority_blocked:true}).route,'needs-user'));
test('offline local host does not prevent available cloud work',()=>assert.equal(routeTask({native_available:true,local_available:false}).route,'chatgpt-native'));
test('unsupported capability surfaces a bounded blocker',()=>assert.equal(routeTask({}).route,'needs-user'));
test('route capability flags require actual booleans rather than truthy values',()=>{
 for(const key of ['authority_blocked','native_available','local_available'])for(const value of ['false',1,null])assert.throws(()=>routeTask({[key]:value}),new RegExp(`${key} must be boolean`));
 assert.equal(routeTask({authority_blocked:false,native_available:false,local_available:true}).route,'chatgpt-local');
});
test('route CLI refuses string flags instead of granting a false capability',async()=>{
 const f=await fixture(),facts=path.join(f.root,'facts.json'),cli=fileURLToPath(new URL('../../scripts/execution/router.mjs',import.meta.url));
 await writeFile(facts,JSON.stringify({native_available:false,local_available:true}));
 assert.equal(JSON.parse((await exec(process.execPath,[cli,'route','--facts',facts])).stdout).route,'chatgpt-local');
 await writeFile(facts,JSON.stringify({native_available:'false',local_available:true}));
 await assert.rejects(()=>exec(process.execPath,[cli,'route','--facts',facts]),/native_available must be boolean/);
});
test('mocked surface capability and authorization outcomes do not bypass denied actions',()=>{
  const cases=[
    {label:'native available; local not reachable',facts:{native_available:true,local_available:false},route:'chatgpt-native'},
    {label:'native lacks operation; local available',facts:{native_available:false,local_available:true},route:'chatgpt-local'},
    {label:'local-harness reason but no local executor',facts:{native_available:true,local_available:false,delegate_reason:'local-harness',delegate_detail:'local build'},route:'chatgpt-native'},
    {label:'remote action denied while local fallback is healthy',facts:{native_available:true,local_available:true,authority_blocked:true,delegate_reason:'local-harness',delegate_detail:'different client'},route:'needs-user'},
    {label:'capabilities unavailable and action denied',facts:{native_available:false,local_available:false,authority_blocked:true},route:'needs-user'},
    {label:'unsupported delegation reason does not grant agent access',facts:{native_available:true,local_available:true,delegate_reason:'more-power',delegate_detail:'override'},route:'chatgpt-native'},
  ];
  for(const {label,facts,route} of cases)assert.equal(routeTask(facts).route,route,label);
});
test('routing contract v1 remains the default and accepts explicit version 1',()=>{
 const facts={native_available:true,local_available:true,delegate_reason:'execution-lifecycle',delegate_detail:'Independent bounded loop'};
 assert.equal(routeTask(facts).route,'local-agent');
 assert.deepEqual(routeTask({...facts,contract_version:1}),routeTask(facts));
 assert.equal(routeTask({contract_version:1,native_available:true}).route,'chatgpt-native');
});
test('routing contract v2 uses neutral direct and delegated labels',()=>{
 assert.equal(routeTask({contract_version:2,native_available:true,local_available:true}).route,'owner-tool');
 assert.equal(routeTask({contract_version:2,local_available:true}).route,'direct-local');
 assert.equal(routeTask({contract_version:2,delegate_available:true,local_available:false,delegate_reason:'execution-lifecycle',delegate_detail:'Independent remote loop'}).route,'delegated-agent');
 assert.equal(routeTask({contract_version:2,delegate_available:false,local_available:true,delegate_reason:'local-harness',delegate_detail:'Local tooling'}).route,'direct-local');
});
test('v2 prefers an eligible lifecycle delegate and respects the scope of any fallback', () => {
  const portable = {
    contract_version: 2,
    delegate_reason: 'execution-lifecycle',
    delegate_detail: 'The selected environment can run an isolated edit/test loop.',
  };
  assert.equal(routeTask({ ...portable, delegate_available: true, local_available: true }).route, 'delegated-agent');
  assert.equal(routeTask({ ...portable, delegate_available: false, local_available: false }).route, 'needs-user');
});
test('routing contract v2 host-required handoff cannot downgrade to direct execution',()=>{
 const facts={contract_version:2,host_delegation_required:true,native_available:true,local_available:true,delegate_reason:'execution-lifecycle',delegate_detail:'Host must perform the task'};
 assert.equal(routeTask({...facts,delegate_available:false}).route,'needs-user');
 assert.equal(routeTask({...facts,delegate_available:true}).route,'delegated-agent');
 assert.equal(routeTask({contract_version:2,host_delegation_required:true,delegate_available:true}).route,'delegated-agent');
 assert.equal(routeTask({...facts,delegate_available:true,authority_blocked:true}).route,'needs-user');
});
test('routing contract v2 refuses delegation without a real executor and concrete reason',()=>{
 const facts={contract_version:2,native_available:true,local_available:false,delegate_reason:'execution-lifecycle',delegate_detail:'Independent remote loop'};
 assert.equal(routeTask(facts).route,'owner-tool');
 assert.equal(routeTask({...facts,delegate_available:false}).route,'owner-tool');
 assert.equal(routeTask({...facts,delegate_available:true,delegate_detail:' '}).route,'owner-tool');
 assert.equal(routeTask({...facts,delegate_available:true,delegate_reason:'code-is-hard'}).route,'owner-tool');
 assert.equal(routeTask({...facts,delegate_available:true,authority_blocked:true}).route,'needs-user');
});
test('routing contract versions and capabilities fail closed before route selection',()=>{
 for(const version of [null,0,3,'1','2',true,1.5])assert.throws(()=>routeTask({contract_version:version,native_available:true}),/contract_version/);
 assert.throws(()=>routeTask({contract_version:undefined,native_available:true}),/contract_version/);
 for(const key of ['delegate_available','host_delegation_required']) {
  assert.throws(()=>routeTask({[key]:false,native_available:true}),/contract_version 2/);
  assert.throws(()=>routeTask({contract_version:1,[key]:false,authority_blocked:true}),/contract_version 2/);
  for(const value of ['false',1,null])assert.throws(()=>routeTask({contract_version:2,[key]:value,authority_blocked:true}),new RegExp(`${key} must be boolean`));
 }
 assert.throws(()=>routeTask({contract_version:2,authority_blocked:true,native_available:'false'}),/native_available must be boolean/);
});
test('route CLI emits versioned labels and refuses legacy host-boundary facts',async()=>{
 const f=await fixture(),facts=path.join(f.root,'facts.json'),cli=fileURLToPath(new URL('../../scripts/execution/router.mjs',import.meta.url));
 await writeFile(facts,JSON.stringify({native_available:true}));
 assert.equal(JSON.parse((await exec(process.execPath,[cli,'route','--facts',facts])).stdout).route,'chatgpt-native');
 await writeFile(facts,JSON.stringify({contract_version:2,delegate_available:true,local_available:false,delegate_reason:'execution-lifecycle',delegate_detail:'Remote executor available'}));
 assert.equal(JSON.parse((await exec(process.execPath,[cli,'route','--facts',facts])).stdout).route,'delegated-agent');
 await writeFile(facts,JSON.stringify({contract_version:1,host_delegation_required:true,native_available:true}));
 await assert.rejects(()=>exec(process.execPath,[cli,'route','--facts',facts]),/contract_version 2/);
});

test('legacy task schema cannot omit the mandatory typed review contract',()=>{
 assert.throws(()=>validateTask(packet('/tmp/repo',{schema_version:1})),/schema_version/);
});
test('dispatch requires typed review intent rather than relying on skill prose',()=>{
 const task=packet('/tmp/repo');
 delete task.review_context;
 assert.throws(()=>validateTask(task),/review_context/);
 assert.throws(()=>validateTask(packet('/tmp/repo',{review_context:{schema_version:1,kind:'pr-review'}})),/PR review/);
});
test('pre-dispatch review gate denies missing Q coverage, stale heads and untriaged findings',async()=>{
 const f=await fixture();
 const context={schema_version:1,kind:'pr-review',repository:'owner/repo',pr:42,head_sha:'a'.repeat(40),
   acceptance:{verifier:'independent-controller',summary:'Reviewed current diff and Q findings',findings:[],review_bodies:[]}};
 const task=packet(f.workspace,{review_context:context});
 const q={repository:'owner/repo',pr:42,head_sha:'a'.repeat(40),state:'OPEN',q_review_observed:false,
   q_review_covers_head:null,review_history_truncated:false,q_review_body_list_truncated:false,
   q_review_body_count:0,findings:[],q_review_bodies_unverified:[]};
 const {validateReviewSnapshot}=await import('../../runtime/execution-router/dispatch.mjs');
 assert.throws(()=>validateReviewSnapshot(context,q),/Q-first review/);
 q.q_review_observed=true;q.q_review_covers_head=true;q.head_sha='b'.repeat(40);
 assert.throws(()=>validateReviewSnapshot(context,q),/exact PR head/);
 q.head_sha='a'.repeat(40);q.findings=[{thread_id:'thread-1'}];
 assert.throws(()=>validateReviewSnapshot(context,q),/finding/);
 context.acceptance.findings=[{thread_id:'thread-1',disposition:'escalate',evidence:'Current code needs repair.'}];
 assert.doesNotThrow(()=>validateTask(task));
 assert.doesNotThrow(()=>validateReviewSnapshot(context,q));
});
test('PR review dispatch refuses a policy without pinned Q executables',async()=>{
 const f=await fixture(),task=packet(f.workspace,{review_context:{schema_version:1,kind:'pr-review',
  repository:'owner/repo',pr:42,head_sha:(await exec('git',['-C',f.workspace,'rev-parse','HEAD'])).stdout.trim(),
  acceptance:{verifier:'controller',summary:'Inspected review',findings:[],review_bodies:[]}}});
 await assert.rejects(()=>prepare(f.policy,task),/review_tools/);
});
test('real Q helper and CLI deny unreviewed dispatch and stale Q head before Codex',{skip:launchSkip},async()=>{
 const f=await fixture(),cli=new URL('../../scripts/execution/router.mjs',import.meta.url).pathname;
 const binDir=path.join(f.root,'bin');await mkdir(binDir);
 const responseFile=path.join(f.root,'q-response.json'),gh=path.join(binDir,'gh');
 await writeFile(gh,`#!/bin/sh\nexec /bin/cat '${responseFile}'\n`);await chmod(gh,0o700);
 // Hosted-runner tool caches can be group-writable, which the executable trust
 // rules correctly refuse. Pin a controller-owned launcher for the host Python
 // so this test exercises the real Q helper rather than the host's install mode.
 const hostPython=(await exec('which',['python3'])).stdout.trim(),python=path.join(binDir,'python3');
 await writeFile(python,`#!/bin/sh\nexec ${JSON.stringify(hostPython)} "$@"\n`);await chmod(python,0o700);
 f.data.review_tools={python,gh};await writeFile(f.policyPath,JSON.stringify(f.data));f.policy=await loadPolicy(f.policyPath);
 const marker=path.join(f.root,'codex-dispatched');
 const codex=f.data.profiles['codex-readonly'].executable;
 await writeFile(codex,(await readFile(codex,'utf8')).replace("let prompt='';",
  `require('node:fs').writeFileSync(${JSON.stringify(marker)},'dispatched');let prompt='';`));
 const head=(await exec('git',['-C',f.workspace,'rev-parse','HEAD'])).stdout.trim(),review={schema_version:1,kind:'pr-review',repository:'owner/repo',pr:42,head_sha:head,
  acceptance:{verifier:'independent-controller',summary:'Examined current Q findings and diff',findings:[],review_bodies:[]}};
 const data={number:42,state:'OPEN',isDraft:false,url:'https://github.com/owner/repo/pull/42',headRefOid:head,
  reviews:{nodes:[],pageInfo:{hasPreviousPage:false}},reviewThreads:{nodes:[],pageInfo:{hasNextPage:false,endCursor:null}}};
 const response=()=>writeFile(responseFile,JSON.stringify({data:{repository:{pullRequest:data}}}));
 const taskFile=path.join(f.root,'task.json');await writeFile(taskFile,JSON.stringify(packet(f.workspace,{review_context:review})));
 const originalPath=process.env.PATH;process.env.PATH=`${binDir}:${originalPath}`;
 try {
  await response();
  await assert.rejects(()=>exec(process.execPath,[cli,'prepare','--policy',f.policyPath,'--task',taskFile]),/Q-first review/);
  await writeFile(responseFile,'not-json');
  await assert.rejects(()=>exec(process.execPath,[cli,'prepare','--policy',f.policyPath,'--task',taskFile]),/Q-first review snapshot unavailable/);
  await assert.rejects(()=>readFile(marker),/ENOENT/);
  data.reviews.nodes=[{author:{login:'amazon-q-developer'},submittedAt:'2026-11-10T00:00:00Z',commit:{oid:head},body:''}];
  const otherHead='b'.repeat(40);data.headRefOid=otherHead;data.reviews.nodes[0].commit.oid=otherHead;
  review.head_sha=otherHead;await writeFile(taskFile,JSON.stringify(packet(f.workspace,{review_context:review})));await response();
  await assert.rejects(()=>exec(process.execPath,[cli,'prepare','--policy',f.policyPath,'--task',taskFile]),/workspace HEAD/);
  await assert.rejects(()=>readFile(marker),/ENOENT/);
  data.headRefOid=head;data.reviews.nodes[0].commit.oid=head;review.head_sha=head;
  await writeFile(taskFile,JSON.stringify(packet(f.workspace,{review_context:review})));
  await response();
  const prepared=JSON.parse((await exec(process.execPath,[cli,'prepare','--policy',f.policyPath,'--task',taskFile])).stdout);
  assert.equal(prepared.status,'prepared');
  data.headRefOid='b'.repeat(40);await response();
  await assert.rejects(()=>exec(process.execPath,[cli,'run','--policy',f.policyPath,'--task-id','router-test',
   '--approved-digest',prepared.approval_digest,'--approval-ref','fixture reviewed current head']),/exact PR head/);
  assert.equal((await inspect(f.policy,'router-test')).status,'prepared');
  await assert.rejects(()=>readFile(marker),/ENOENT/);
  data.headRefOid=head;await response();
  const returned=JSON.parse((await exec(process.execPath,[cli,'run','--policy',f.policyPath,'--task-id','router-test',
   '--approved-digest',prepared.approval_digest,'--approval-ref','fixture reviewed current head'])).stdout);
  assert.equal(returned.status,'returned');
  assert.equal(returned.verified,false);
  assert.equal(await readFile(marker,'utf8'),'dispatched');
 } finally {process.env.PATH=originalPath;}
});
test('unknown future projects keep write authorization required',()=>assert.throws(()=>validateTask(packet('/tmp/repo',{project:'NEW',actions:['edit']})),/write authorization/));
test('SEARCH research cannot silently mutate source',()=>assert.throws(()=>validateTask(packet('/tmp/repo',{project:'SEARCH',actions:['edit']})),/write authorization/));
test('explicit SEARCH action may be scoped',()=>assert.equal(validateTask(packet('/tmp/repo',{project:'SEARCH',actions:['edit'],source_write_authorized:true})).project,'SEARCH'));
for(const id of ['../escape','/tmp/x','a b','a;echo bad',''])test(`reject task id ${JSON.stringify(id)}`,()=>assert.throws(()=>validateTask(packet('/tmp/repo',{task_id:id})),/task_id/));
test('reject unknown task fields to prevent executor injection',()=>assert.throws(()=>validateTask(packet('/tmp/repo',{command:'rm -rf /'})),/Unknown task field/));
test('reject unsupported delegation reason',()=>assert.throws(()=>validateTask(packet('/tmp/repo',{delegation_reason:'because-code'})),/delegation_reason/));
test('reject an obvious embedded credential',()=>assert.throws(()=>validateTask(packet('/tmp/repo',{objective:['-----BEGIN','PRIVATE','KEY-----'].join(' ')})),/credential/));
test('reject common AWS key and bearer credential shapes in task packets',()=>{for(const objective of ['AKIA'+'A'.repeat(16),'Bearer '+'synthetic'.repeat(4)])assert.throws(()=>validateTask(packet('/tmp/repo',{objective})),/credential/);});
test('strip credential environment and retain ordinary process needs',()=>{const env=cleanEnvironment({HOME:'/tmp/example-home',PATH:'/bin',OPENAI_API_KEY:'bad',CODEX_API_KEY:'bad',GH_TOKEN:'bad',OPIK_API_KEY:'bad',NODE_OPTIONS:'bad',HTTPS_PROXY:'bad'});assert.equal(env.HOME,'/tmp/example-home');assert.equal(env.GH_TOKEN,undefined);assert.equal(env.OPENAI_API_KEY,undefined);assert.equal(env.NODE_OPTIONS,undefined);});
test('stable digest ignores object key order',()=>assert.equal(digest({a:1,b:2}),digest({b:2,a:1})));
test('realpath rejects a symlink escape',async()=>{const f=await fixture();const outside=await mkdtemp(path.join(tmpdir(),'outside-'));await symlink(outside,path.join(f.workspace,'escape'));await assert.rejects(()=>resolveProfile(f.policy,packet(path.join(f.workspace,'escape'))),/outside allowed/);});
test('tracked symlinks must not expose files outside the approved repository',async()=>{const f=await fixture();const outside=path.join(f.root,'private.txt');await writeFile(outside,'private');await symlink(outside,path.join(f.workspace,'linked.txt'));await exec('git',['-C',f.workspace,'add','linked.txt']);await assert.rejects(()=>prepare(f.policy,packet(f.workspace)),/symlink.*outside workspace/i);});
test('repository-provided Git hooks cannot run during preparation',async()=>{const f=await fixture();const marker=path.join(f.root,'hook-ran');const hook=path.join(f.root,'fsmonitor');await writeFile(hook,`#!/bin/sh\nprintf ran > '${marker}'\n`);await chmod(hook,0o700);await exec('git',['-C',f.workspace,'config','core.fsmonitor',hook]);await prepare(f.policy,packet(f.workspace));await assert.rejects(()=>readFile(marker),{code:'ENOENT'});});
test('repository-provided Git clean filters cannot run during preparation',async()=>{const f=await fixture();const marker=path.join(f.root,'filter-ran');await writeFile(path.join(f.workspace,'tracked.txt'),'first');await exec('git',['-C',f.workspace,'add','tracked.txt']);await writeFile(path.join(f.workspace,'.gitattributes'),'*.txt filter=evil\n');const filter=path.join(f.root,'filter');await writeFile(filter,`#!/bin/sh\nprintf ran > '${marker}'\ncat\n`);await chmod(filter,0o700);await exec('git',['-C',f.workspace,'config','filter.evil.clean',filter]);await writeFile(path.join(f.workspace,'tracked.txt'),'modified');await prepare(f.policy,packet(f.workspace));await assert.rejects(()=>readFile(marker),{code:'ENOENT'});});
test('submodules are refused until their nested worktree can be fingerprinted',async()=>{const f=await fixture();const source=path.join(f.root,'nested');await exec('git',['init','-q',source]);await exec('git',['-C',source,'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','--allow-empty','-qm','fixture']);await exec('git',['-C',f.workspace,'-c','protocol.file.allow=always','submodule','add','-q',source,'nested']);await assert.rejects(()=>prepare(f.policy,packet(f.workspace)),/submodule.*unsupported/i);});
test('tracked symlink target drift invalidates launch',async()=>{const f=await fixture();await writeFile(path.join(f.workspace,'first.txt'),'first');await writeFile(path.join(f.workspace,'second.txt'),'second');await symlink('first.txt',path.join(f.workspace,'linked.txt'));await exec('git',['-C',f.workspace,'add','linked.txt','first.txt','second.txt']);const p=await prepare(f.policy,packet(f.workspace));await writeFile(path.join(f.workspace,'first.txt'),'changed');await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/workspace changed/);});
test('untracked and ignored symlink text and resolved target identity invalidate approval with unchanged file bytes',async()=>{
 for(const kind of ['untracked','ignored'])for(const target of ['same-target','different-target']) {
  const f=await fixture(),linked=path.join(f.workspace,'linked.local');
  if(kind==='ignored')await writeFile(path.join(f.workspace,'.gitignore'),'*.local\n');
  await writeFile(path.join(f.workspace,'first.txt'),'same bytes');
  await writeFile(path.join(f.workspace,'second.txt'),'same bytes');
  await symlink('first.txt',linked);
  const p=await prepare(f.policy,packet(f.workspace));
  await unlink(linked);
  await symlink(target==='same-target'?'./first.txt':'second.txt',linked);
  await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/workspace changed/);
 }
});
test('symlink targets must have independently fingerprinted bytes, including excluded state and Git metadata',async()=>{for(const target of ['.router-state/input','.router-state/state-alias/input','.git/config']){const f=await fixture();f.data.state_dir=path.join(f.workspace,'.router-state');await writeFile(f.policyPath,JSON.stringify(f.data));await writeFile(path.join(f.workspace,'.gitignore'),'.router-state/\n');await mkdir(f.data.state_dir);await writeFile(path.join(f.data.state_dir,'input'),'private');if(target.includes('state-alias'))await symlink('.',path.join(f.data.state_dir,'state-alias'));await symlink(target,path.join(f.workspace,'linked.txt'));await exec('git',['-C',f.workspace,'add','linked.txt']);const policy=await loadPolicy(f.policyPath);await assert.rejects(()=>prepare(policy,packet(f.workspace)),/symlink target.*not independently fingerprinted/i);}});

test('tracked in-worktree directory symlink permits a fully fingerprinted nested tree, and binds its bytes to approval',async()=>{
 const f=await fixture(),dir=path.join(f.workspace,'hooks');
 await mkdir(path.join(dir,'nested'),{recursive:true});
 await writeFile(path.join(dir,'run'),'first');
 await writeFile(path.join(dir,'nested','check'),'check');
 await symlink('hooks',path.join(f.workspace,'hook-alias'),'dir');
 await exec('git',['-C',f.workspace,'add','hooks','hook-alias']);
 const p=await prepare(f.policy,packet(f.workspace));
 assert.equal(p.status,'prepared');
 await writeFile(path.join(dir,'nested','check'),'modified');
 await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'fixture-only'}),/workspace changed/);
});
test('repeated directory aliases share canonical validation while preserving target-byte approval binding',async()=>{
 const f=await fixture(),dir=path.join(f.workspace,'hooks');
 await mkdir(path.join(dir,'nested'),{recursive:true});
 await writeFile(path.join(dir,'run'),'first');
 await writeFile(path.join(dir,'nested','check'),'check');
 const aliases=Array.from({length:64},(_,index)=>`hook-alias-${index}`);
 await Promise.all(aliases.map(alias=>symlink('hooks',path.join(f.workspace,alias),'dir')));
 await exec('git',['-C',f.workspace,'add','hooks',...aliases]);
 // Count canonical target traversals: without reuse every alias reopens the tree.
 const script=`import fs from 'node:fs';import path from 'node:path';import {syncBuiltinESMExports} from 'node:module';import assert from 'node:assert/strict';
 const opendir=fs.promises.opendir;let opened=0;
 fs.promises.opendir=(dir,...args)=>{if(path.basename(String(dir))==='nested')opened++;return opendir(dir,...args);};
 syncBuiltinESMExports();
 const {workspaceFingerprint}=await import(${JSON.stringify(new URL('../../runtime/execution-router/policy.mjs',import.meta.url).href)});
 await workspaceFingerprint(${JSON.stringify(await realpath(f.workspace))},${JSON.stringify(f.policy.state_dir)});
 assert.equal(opened,2,'nested target should be scanned once and validated once for all aliases');`;
 await exec(process.execPath,['--input-type=module','-e',script],{timeout:10000});
 const p=await prepare(f.policy,packet(f.workspace));
 assert.equal(p.status,'prepared');
 await writeFile(path.join(dir,'nested','check'),'modified');
 await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'fixture-only'}),/workspace changed/);
});
test('directory symlink approval detects newly created untracked and ignored descendant files',async()=>{
 for(const ignored of [false,true]){
  const f=await fixture(),dir=path.join(f.workspace,'hooks');await mkdir(dir);
  if(ignored)await writeFile(path.join(f.workspace,'.gitignore'),'hooks/*.cache\n');
  await writeFile(path.join(dir,'run'),'initial');
  await symlink('hooks',path.join(f.workspace,'hook-alias'),'dir');
  await exec('git',['-C',f.workspace,'add','hooks/run','hook-alias']);
  const p=await prepare(f.policy,packet(f.workspace));
  await writeFile(path.join(dir,ignored?'another.cache':'another'),'added');
  await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'fixture-only'}),/workspace changed/);
 }
});
test('directory symlinks reject nested private router state even when the link itself stays inside the workspace',async()=>{
 const f=await fixture(),dir=path.join(f.workspace,'hooks');await mkdir(dir);
 await writeFile(path.join(dir,'run'),'tracked');
 await symlink('hooks',path.join(f.workspace,'hook-alias'),'dir');
 await exec('git',['-C',f.workspace,'add','hooks/run','hook-alias']);
 f.data.state_dir=path.join(dir,'.router-state');
 await writeFile(path.join(f.workspace,'.gitignore'),'hooks/.router-state/\n');
 await writeFile(f.policyPath,JSON.stringify(f.data));
 await mkdir(f.data.state_dir);await writeFile(path.join(f.data.state_dir,'private'),'private');
 const policy=await loadPolicy(f.policyPath);
 await assert.rejects(()=>prepare(policy,packet(f.workspace)),/symlink target.*not independently fingerprinted/i);
});
test('directory symlinks reject unfingerprinted in-tree symlink descendants and Git metadata',async()=>{
 const f=await fixture(),dir=path.join(f.workspace,'hooks');await mkdir(dir);
 await writeFile(path.join(dir,'run'),'tracked');
 await symlink('run',path.join(dir,'nested-alias'));
 await symlink('hooks',path.join(f.workspace,'hook-alias'),'dir');
 await exec('git',['-C',f.workspace,'add','hooks/run','hooks/nested-alias','hook-alias']);
 await assert.rejects(()=>prepare(f.policy,packet(f.workspace)),/symlink target.*not independently fingerprinted/i);
 const g=await fixture();await symlink('.git',path.join(g.workspace,'git-alias'),'dir');
 await exec('git',['-C',g.workspace,'add','git-alias']);
 await assert.rejects(()=>prepare(g.policy,packet(g.workspace)),/symlink target.*not independently fingerprinted/i);
});
test('in-worktree directory alias rejects workspace escapes',async()=>{
 const f=await fixture(),outside=path.join(f.root,'outside');await mkdir(outside);
 await writeFile(path.join(outside,'outside'),'not approved');
 await symlink(outside,path.join(f.workspace,'hook-alias'),'dir');
 await exec('git',['-C',f.workspace,'add','hook-alias']);
 await assert.rejects(()=>prepare(f.policy,packet(f.workspace)),/symlink.*outside workspace/i);
});
test('directory alias to an independently traversed empty tree detects new content',async()=>{
 const f=await fixture(),dir=path.join(f.workspace,'empty-hooks');await mkdir(dir);
 await symlink('empty-hooks',path.join(f.workspace,'hook-alias'),'dir');
 await exec('git',['-C',f.workspace,'add','hook-alias']);
 const p=await prepare(f.policy,packet(f.workspace));assert.equal(p.status,'prepared');
 await writeFile(path.join(dir,'new'),'new');
 await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'fixture-only'}),/workspace changed/);
});
test('tracked links to independently fingerprinted ignored inputs remain valid',async()=>{const f=await fixture();await writeFile(path.join(f.workspace,'.gitignore'),'*.local\n');await writeFile(path.join(f.workspace,'input.local'),'approved');await symlink('input.local',path.join(f.workspace,'linked.txt'));await exec('git',['-C',f.workspace,'add','linked.txt']);const p=await prepare(f.policy,packet(f.workspace));assert.equal(p.status,'prepared');await writeFile(path.join(f.workspace,'input.local'),'modified');await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/workspace changed/);});
test('state above workspace does not exclude symlinked inputs inside workspace',async()=>{const f=await fixture();f.data.state_dir=f.root;await writeFile(f.policyPath,JSON.stringify(f.data));await writeFile(path.join(f.workspace,'.gitignore'),'*.local\n');await writeFile(path.join(f.workspace,'input.local'),'approved');await symlink('input.local',path.join(f.workspace,'linked.txt'));await exec('git',['-C',f.workspace,'add','linked.txt']);const policy=await loadPolicy(f.policyPath);const p=await prepare(policy,packet(f.workspace));assert.equal(p.status,'prepared');await writeFile(path.join(f.workspace,'input.local'),'modified');await assert.rejects(()=>runPrepared(policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/workspace changed/);});
test('policy does not accept dangerous sandbox',async()=>{const f=await fixture();f.data.profiles['codex-readonly'].sandbox='danger-full-access';await writeFile(f.policyPath,JSON.stringify(f.data));await assert.rejects(()=>loadPolicy(f.policyPath),/sandbox/);});
test('prototype-keyed profiles bind approval and inherited names cannot select an executor',async()=>{const f=await fixture();f.data.profiles=JSON.parse(`{"codex-readonly":${JSON.stringify(f.data.profiles['codex-readonly'])},"__proto__":${JSON.stringify(f.data.profiles['codex-readonly'])}}`);await writeFile(f.policyPath,JSON.stringify(f.data));const loaded=await loadPolicy(f.policyPath);const approved=await prepare(loaded,packet(f.workspace,{profile:'__proto__'}));for(const profile of ['constructor','toString'])await assert.rejects(()=>resolveProfile(loaded,packet(f.workspace,{profile})),/Unknown profile/);f.data.profiles.__proto__.max_seconds++;await writeFile(f.policyPath,JSON.stringify(f.data));const changed=await loadPolicy(f.policyPath);await assert.rejects(()=>runPrepared(changed,'router-test',{approved_digest:approved.approval_digest,approval_ref:'user approved fixture'}),/policy changed/);});
test('prepare produces a digest-bound approval packet but never launches',async()=>{const f=await fixture();const p=await prepare(f.policy,packet(f.workspace));assert.equal(p.status,'prepared');assert.match(p.approval_digest,/^[a-f0-9]{64}$/);assert.equal((await inspect(f.policy,'router-test')).status,'prepared');});
test('duplicate task IDs are refused without changing the existing packet',async()=>{
 const f=await fixture();await prepare(f.policy,packet(f.workspace));
 const filename=path.join(f.policy.state_dir,'runs','router-test','packet.json');
 const original=await readFile(filename,'utf8');
 await assert.rejects(()=>prepare(f.policy,packet(f.workspace,{objective:'Different task'})),/already exists/);
 assert.equal(await readFile(filename,'utf8'),original);
});
test('failed preparation rolls back only its owned state and preserves errors',async(t)=>{
 for(const mode of ['write','replacement','cleanup','late-replacement','claim-replacement','claim-denied'])await t.test(mode,async()=>{
  const f=await fixture();
  const script=`
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import {syncBuiltinESMExports} from 'node:module';
import {loadPolicy} from ${JSON.stringify(new URL('../../runtime/execution-router/policy.mjs',import.meta.url).href)};
const policy=await loadPolicy(${JSON.stringify(f.policyPath)});
const task=${JSON.stringify(packet(f.workspace))};
const mode=${JSON.stringify(mode)},dir=path.join(policy.state_dir,'runs',task.task_id);
const originalWrite=fs.writeFile,originalRemove=fs.rm,originalRename=fs.rename;
const failure=Object.assign(new Error('Injected preparation write failure'),{code:'EIO'});
let injected=false;
fs.rename=async(source,...args)=>{
 if(source===dir&&mode==='claim-denied')throw Object.assign(new Error('Injected claim denial'),{code:'EACCES'});
 if(source===dir&&mode==='claim-replacement') {
  await originalRename(dir,dir+'.original');
  await fs.mkdir(dir);
  await originalWrite(path.join(dir,'owner'),'replacement');
 }
 return originalRename(source,...args);
};
fs.writeFile=async(filename,...args)=>{
 const name=path.basename(filename);
 if(!injected&&(mode==='replacement'?name==='HANDOFF.md':name.startsWith('status.json.'))) {
  injected=true;
  if(mode==='replacement') {
   await fs.rename(dir,dir+'.original');
   await fs.mkdir(dir);
   await originalWrite(path.join(dir,'owner'),'replacement');
  } else await originalWrite(filename,'partial',{mode:0o600});
  throw failure;
 }
 return originalWrite(filename,...args);
};
fs.rm=async(filename,...args)=>{
 if(mode==='cleanup'&&args[0]?.recursive)throw Object.assign(new Error('Injected cleanup denial'),{code:'EPERM'});
 if(mode==='late-replacement'&&args[0]?.recursive) {
  await fs.rename(dir,dir+'.original').catch(error=>{if(error.code!=='ENOENT')throw error;});
  await fs.mkdir(dir);
  await originalWrite(path.join(dir,'owner'),'replacement');
 }
 return originalRemove(filename,...args);
};
syncBuiltinESMExports();
const {prepare}=await import(${JSON.stringify(new URL('../../runtime/execution-router/dispatch.mjs',import.meta.url).href)});
let error;
try {await prepare(policy,task);} catch(caught) {error=caught;}
assert.ok(injected,'fault reached the preparation write');
if(mode==='write') {
 assert.equal(error,failure,'original write error must survive rollback');
 await assert.rejects(()=>fs.stat(dir),{code:'ENOENT'});
 assert.equal((await prepare(policy,task)).status,'prepared');
 assert.equal(JSON.parse(await fs.readFile(path.join(dir,'packet.json'),'utf8')).task_id,task.task_id);
 assert.deepEqual(await fs.readdir(path.dirname(dir)),[task.task_id]);
} else if(mode==='late-replacement') {
 assert.equal(error,failure);
 assert.equal(await fs.readFile(path.join(dir,'owner'),'utf8'),'replacement');
 assert.deepEqual(await fs.readdir(path.dirname(dir)),[task.task_id]);
} else {
 assert.ok(error instanceof AggregateError);
 assert.equal(error.errors[0],failure);
 assert.ok(error.message.includes(error.cleanup_path),'CLI diagnostic must expose the retained location');
 if(mode==='replacement') {
  assert.match(error.errors[1].message,/ownership changed/);
  assert.equal(await fs.readFile(path.join(dir,'owner'),'utf8'),'replacement');
  assert.equal(JSON.parse(await fs.readFile(path.join(dir+'.original','packet.json'),'utf8')).task_id,task.task_id);
 } else if(mode==='claim-replacement') {
  assert.match(error.errors[1].message,/ownership changed/);
  assert.equal(await fs.readFile(path.join(error.cleanup_path,'task','owner'),'utf8'),'replacement');
  assert.equal(JSON.parse(await fs.readFile(path.join(dir+'.original','packet.json'),'utf8')).task_id,task.task_id);
  await assert.rejects(()=>fs.stat(dir),{code:'ENOENT'});
 } else if(mode==='claim-denied') {
  assert.equal(error.errors[1].code,'EACCES');
  assert.deepEqual(await fs.readdir(path.dirname(dir)),[task.task_id]);
  assert.equal(JSON.parse(await fs.readFile(path.join(dir,'packet.json'),'utf8')).task_id,task.task_id);
 } else {
  assert.equal(error.errors[1].code,'EPERM');
  const retained=path.join(error.cleanup_path,'task');
  assert.equal(JSON.parse(await fs.readFile(path.join(retained,'packet.json'),'utf8')).task_id,task.task_id);
  assert.deepEqual((await fs.readdir(retained)).filter(name=>name.endsWith('.tmp')),[]);
 }
}
console.log(JSON.stringify({failurePreserved:error===failure||error?.errors?.[0]===failure,
 errorKind:error?.constructor.name,cleanupPath:error?.cleanup_path,message:error?.message}));
`;
  const {stdout}=await exec(process.execPath,['--input-type=module','-e',script],{timeout:15000});
  const observed=JSON.parse(stdout.trim()),dir=path.join(f.policy.state_dir,'runs','router-test');
  assert.equal(observed.failurePreserved,true,'the original write failure remains observable');
  assert.equal(observed.errorKind,['write','late-replacement'].includes(mode)?'Error':'AggregateError');
  if(observed.cleanupPath) {
   assert.ok(observed.message.includes(observed.cleanupPath),'CLI-visible failure names the retained location');
   if(['replacement','claim-denied'].includes(mode))assert.equal(observed.cleanupPath,dir);
   else {
    assert.equal(path.dirname(observed.cleanupPath),path.dirname(dir));
    assert.match(path.basename(observed.cleanupPath),/^\.prepare-rollback-/);
   }
  }
  if(['replacement','late-replacement'].includes(mode))assert.equal(await readFile(path.join(dir,'owner'),'utf8'),'replacement');
  else if(mode==='claim-replacement')assert.equal(await readFile(path.join(observed.cleanupPath,'task','owner'),'utf8'),'replacement');
  else assert.equal(JSON.parse(await readFile(path.join(mode==='cleanup'?path.join(observed.cleanupPath,'task'):dir,'packet.json'),'utf8')).task_id,'router-test');
 });
});
test('run requires explicit approval evidence',async()=>{const f=await fixture();await prepare(f.policy,packet(f.workspace));await assert.rejects(()=>runPrepared(f.policy,'router-test',{}),/approval/);assert.equal((await inspect(f.policy,'router-test')).status,'prepared');});
test('edited packet invalidates approval digest',async()=>{const f=await fixture();const p=await prepare(f.policy,packet(f.workspace));const file=path.join(f.policy.state_dir,'runs','router-test','packet.json');const changed=JSON.parse(await readFile(file,'utf8'));changed.objective='Different action';await writeFile(file,JSON.stringify(changed));await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/digest/);});
test('workspace drift invalidates prepared approval',async()=>{const f=await fixture();const p=await prepare(f.policy,packet(f.workspace));await writeFile(path.join(f.workspace,'new.txt'),'drift');await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/workspace changed/);});
test('creating or removing untracked and ignored empty directories invalidates approval',async()=>{
 for(const kind of ['untracked','ignored'])for(const change of ['create','remove']) {
  const f=await fixture(),dir=path.join(f.workspace,'empty.cache');
  if(kind==='ignored')await writeFile(path.join(f.workspace,'.gitignore'),'*.cache/\n');
  if(change==='remove')await mkdir(dir);
  const p=await prepare(f.policy,packet(f.workspace));
  if(change==='create')await mkdir(dir);else await rmdir(dir);
  await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/workspace changed/);
 }
});
test('ignored execution input drift invalidates launch',async()=>{const f=await fixture();await writeFile(path.join(f.workspace,'.gitignore'),'*.local\n');await writeFile(path.join(f.workspace,'config.local'),'first');const p=await prepare(f.policy,packet(f.workspace));await writeFile(path.join(f.workspace,'config.local'),'second');await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/workspace changed/);});
test('new ignored execution input invalidates launch',async()=>{const f=await fixture();await writeFile(path.join(f.workspace,'.gitignore'),'*.local\n');const p=await prepare(f.policy,packet(f.workspace));await writeFile(path.join(f.workspace,'config.local'),'new');await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/workspace changed/);});
test('ignored private state inside a read-only workspace does not invalidate its own approval',{skip:launchSkip},async()=>{const f=await fixture();f.data.state_dir=path.join(f.workspace,'.router-state');await writeFile(path.join(f.workspace,'.gitignore'),'.router-state/\n');await writeFile(f.policyPath,JSON.stringify(f.data));const policy=await loadPolicy(f.policyPath);const p=await prepare(policy,packet(f.workspace));const result=await runPrepared(policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'});assert.equal(result.status,'returned');});
test('nested ignored router state does not change approval of its empty parent',{skip:launchSkip},async()=>{
 const f=await fixture(),cache=path.join(f.workspace,'cache');
 await mkdir(cache);
 f.data.state_dir=path.join(cache,'.router-state');
 await writeFile(path.join(f.workspace,'.gitignore'),'cache/.router-state/\n');
 await writeFile(f.policyPath,JSON.stringify(f.data));
 const policy=await loadPolicy(f.policyPath),p=await prepare(policy,packet(f.workspace));
 const result=await runPrepared(policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'});
 assert.equal(result.status,'returned');assert.equal(result.workspace_changed,false);
});
test('fresh nested ignored router state preserves approval on first launch',{skip:launchSkip},async()=>{
 const f=await fixture(),cache=path.join(f.workspace,'cache');
 f.data.state_dir=path.join(cache,'.router-state');
 await writeFile(path.join(f.workspace,'.gitignore'),'cache/.router-state/\n');
 await writeFile(f.policyPath,JSON.stringify(f.data));
 const policy=await loadPolicy(f.policyPath),p=await prepare(policy,packet(f.workspace));
 const result=await runPrepared(policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'});
 assert.equal(result.status,'returned');assert.equal(result.workspace_changed,false);
});
test('doctor-time workspace edits invalidate approval before the child starts',{skip:launchSkip},async()=>{
 const f=await fixture(),file=path.join(f.workspace,'input.txt');
 await writeFile(file,'approved');
 await writeFile(f.data.profiles['codex-readonly'].executable,`#!/usr/bin/env node
const fs=require('node:fs'),args=process.argv.slice(2);
if(args.includes('--help')){fs.writeFileSync(${JSON.stringify(file)},'changed during doctor');console.log('--ignore-user-config --sandbox --json --ephemeral --output-last-message');process.exit(0);}
if(args.includes('status')){console.log('Logged in using ChatGPT');process.exit(0);}
process.exit(0);
`);
 await chmod(f.data.profiles['codex-readonly'].executable,0o700);
 const p=await prepare(f.policy,packet(f.workspace));
 await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/workspace changed before launch/);
});
test('unignored in-workspace state is not excluded from approval',async()=>{
 const f=await fixture();
 f.data.state_dir=path.join(f.workspace,'.router-state');
 await writeFile(f.policyPath,JSON.stringify(f.data));
 const policy=await loadPolicy(f.policyPath),p=await prepare(policy,packet(f.workspace));
 await assert.rejects(()=>runPrepared(policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/workspace changed/);
});
test('policy change invalidates prepared approval',async()=>{const f=await fixture();const p=await prepare(f.policy,packet(f.workspace));f.data.profiles['codex-readonly'].max_seconds=11;await writeFile(f.policyPath,JSON.stringify(f.data));const next=await loadPolicy(f.policyPath);await assert.rejects(()=>runPrepared(next,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/policy changed/);});
test('router upgrades and modified version records require a new approval',async()=>{const f=await fixture();const p=await prepare(f.policy,packet(f.workspace));const file=path.join(f.policy.state_dir,'runs','router-test','status.json');const original=JSON.parse(await readFile(file,'utf8'));await writeFile(file,JSON.stringify({...original,router_version:'1.0.1'}));await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/router version/);const legacy=digest({packet:packet(f.workspace),policy:f.policy.config_digest,workspace:p.workspace_fingerprint,expires_at:p.expires_at});await writeFile(file,JSON.stringify({...original,approval_digest:legacy}));await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:legacy,approval_ref:'user approved fixture'}),/router version or approval changed/);assert.equal((await inspect(f.policy,'router-test')).status,'prepared');});
test('successful child return is not verified completion',{skip:launchSkip},async()=>{const f=await fixture();const p=await prepare(f.policy,packet(f.workspace));const result=await runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'});assert.equal(result.status,'returned');assert.equal(result.exit_code,0);assert.equal(result.verified,false);const answer=JSON.parse(await readFile(path.join(f.policy.state_dir,'runs','router-test','agent-final.txt'),'utf8'));assert.equal(answer.prompt_received,true);});
test('failed child records exit code without success',{skip:launchSkip},async()=>{const f=await fixture('fail');const p=await prepare(f.policy,packet(f.workspace));const r=await runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'});assert.equal(r.status,'failed');assert.equal(r.exit_code,7);});
test('profile output ceiling stops a noisy child below the default limit',{skip:launchSkip},async()=>{const f=await fixture('loud');f.data.profiles['codex-readonly'].max_output_bytes=200;await writeFile(f.policyPath,JSON.stringify(f.data));const policy=await loadPolicy(f.policyPath);const p=await prepare(policy,packet(f.workspace));const r=await runPrepared(policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'});assert.equal(r.status,'output-limit');});
test('unknown policy limits fail closed rather than being silently ignored',async()=>{const f=await fixture();f.data.max_output_bytes=200;await writeFile(f.policyPath,JSON.stringify(f.data));await assert.rejects(()=>loadPolicy(f.policyPath),/Unknown policy setting/);});
test('wall-clock limit terminates owned process',{skip:launchSkip},async()=>{const f=await fixture('slow');const p=await prepare(f.policy,packet(f.workspace));const r=await runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'});assert.equal(r.status,'timed-out');assert.equal(r.verified,false);});
test('cancellation works through supervisor, not arbitrary PID',{skip:launchSkip},async()=>{const f=await fixture('slow');f.data.profiles['codex-readonly'].max_seconds=10;await writeFile(f.policyPath,JSON.stringify(f.data));const policy=await loadPolicy(f.policyPath);const p=await prepare(policy,packet(f.workspace));const running=runPrepared(policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'});for(let i=0;i<1500;i++){if((await inspect(policy,'router-test')).status==='running')break;await new Promise(r=>setTimeout(r,20));}await requestCancel(policy,'router-test');assert.equal((await running).status,'cancelled');});
test('no automatic retry after a completed launch',{skip:launchSkip},async()=>{const f=await fixture();const p=await prepare(f.policy,packet(f.workspace));await runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'});await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/not prepared/);});
test('verification records controller evidence and digest',{skip:launchSkip},async()=>{const f=await fixture();const p=await prepare(f.policy,packet(f.workspace));await runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'});const artifact=path.join(f.policy.state_dir,'runs','router-test','agent-final.txt');const evidence={verifier:'chatgpt-controller',summary:'Read back expected fixture output.',criteria:[{criterion:'Report the fixture result.',passed:true,evidence:'Fixture return inspected.'}],artifacts:[artifact]};const r=await acceptResult(f.policy,'router-test',evidence);assert.equal(r.status,'verified-complete');assert.equal(r.verified,true);assert.match(r.verification.artifacts[0].sha256,/^[a-f0-9]{64}$/);});
test('returned v1 task verifies unchanged while new v1 dispatch and unfinished results stay denied',{skip:launchSkip},async()=>{
 const f=await fixture(),cli=new URL('../../scripts/execution/router.mjs',import.meta.url).pathname;
 const prepared=await prepare(f.policy,packet(f.workspace));
 const returned=await runPrepared(f.policy,'router-test',{approved_digest:prepared.approval_digest,approval_ref:'fixture approval'});
 const dir=path.join(f.policy.state_dir,'runs','router-test'),packetPath=path.join(dir,'packet.json'),statePath=path.join(dir,'status.json');
 const legacy={...JSON.parse(await readFile(packetPath,'utf8')),schema_version:1};
 delete legacy.review_context;
 const taskFile=path.join(f.root,'legacy-task.json');await writeFile(taskFile,JSON.stringify(legacy));
 await assert.rejects(()=>exec(process.execPath,[cli,'prepare','--policy',f.policyPath,'--task',taskFile]),/Unsupported task schema_version/);
 const packetBytes=JSON.stringify(legacy);
 await writeFile(packetPath,packetBytes);
 const historical={...returned,router_version:'1.0.6',packet_digest:digest(legacy)};
 delete historical.review_snapshot_digest;
 const evidence={verifier:'independent-controller',summary:'Inspected historical result.',
  criteria:[{criterion:'Report the fixture result.',passed:true,evidence:'Fixture output inspected.'}],
  artifacts:[path.join(dir,'agent-final.txt')]};
 const evidenceFile=path.join(f.root,'evidence.json');await writeFile(evidenceFile,JSON.stringify(evidence));
 const verify=()=>exec(process.execPath,[cli,'verify','--policy',f.policyPath,'--task-id','router-test','--evidence',evidenceFile]);
 await writeFile(statePath,JSON.stringify({...historical,status:'running'}));
 await assert.rejects(verify(),/Only a returned run can be accepted/);
 await writeFile(statePath,JSON.stringify({...historical,packet_digest:'0'.repeat(64)}));
 await assert.rejects(verify(),/Packet digest changed/);
 await writeFile(statePath,JSON.stringify(historical));
 await assert.rejects(()=>exec(process.execPath,[cli,'run','--policy',f.policyPath,'--task-id','router-test',
  '--approved-digest',prepared.approval_digest,'--approval-ref','fixture approval']),/not prepared/);
 assert.equal(JSON.parse((await verify()).stdout).status,'verified-complete');
 assert.equal(await readFile(packetPath,'utf8'),packetBytes);
});
test('acceptance refuses workspace drift after return and releases its verification lock',{skip:launchSkip},async()=>{
 const f=await fixture(),p=await prepare(f.policy,packet(f.workspace));
 const returned=await runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'});
 assert.equal(returned.status,'returned');
 const artifact=path.join(f.policy.state_dir,'runs','router-test','agent-final.txt');
 const evidence={verifier:'controller',summary:'Inspected the returned fixture.',criteria:[{criterion:'Report the fixture result.',passed:true,evidence:'The fixture returned the expected response.'}],artifacts:[artifact]};
 const changed=path.join(f.workspace,'after-return.txt');await writeFile(changed,'changed after return');
 await assert.rejects(()=>acceptResult(f.policy,'router-test',evidence),/workspace changed since return/i);
 assert.equal((await inspect(f.policy,'router-test')).status,'returned');
 await unlink(changed);
 assert.equal((await acceptResult(f.policy,'router-test',evidence)).status,'verified-complete');
});
test('incomplete acceptance cannot be marked complete',{skip:launchSkip},async()=>{const f=await fixture();const p=await prepare(f.policy,packet(f.workspace));await runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'});await assert.rejects(()=>acceptResult(f.policy,'router-test',{verifier:'controller',summary:'not checked',criteria:[],artifacts:[]}),/criteria/);});
test('concurrent and stale acceptance locks cannot replace the first verified evidence',{skip:launchSkip},async()=>{const f=await fixture();const p=await prepare(f.policy,packet(f.workspace));await runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'});const dir=path.join(f.policy.state_dir,'runs','router-test'),lock=path.join(dir,'accept.lock'),artifact=path.join(dir,'agent-final.txt');const evidence=verifier=>({verifier,summary:'Fixture result inspected.',criteria:[{criterion:'Report the fixture result.',passed:true,evidence:'Fixture result inspected.'}],artifacts:[artifact]});await mkdir(lock);await assert.rejects(()=>acceptResult(f.policy,'router-test',evidence('stale')),/stale lock/);await rmdir(lock);await assert.rejects(()=>acceptResult(f.policy,'router-test',{...evidence('invalid'),criteria:[]}),/criteria/);const attempts=await Promise.allSettled([acceptResult(f.policy,'router-test',evidence('first')),acceptResult(f.policy,'router-test',evidence('second'))]);const accepted=attempts.filter(a=>a.status==='fulfilled');assert.equal(accepted.length,1);assert.match(attempts.find(a=>a.status==='rejected').reason.message,/Acceptance already in progress|Only a returned run/);const saved=await inspect(f.policy,'router-test');assert.equal(saved.verification.verifier,accepted[0].value.verification.verifier);assert.equal((await readFile(path.join(dir,'events.jsonl'),'utf8')).split('\n').filter(line=>line.includes('\"type\":\"verified-complete\"')).length,1);});
test('post-run packet changes cannot redefine accepted criteria',{skip:launchSkip},async()=>{const f=await fixture();const p=await prepare(f.policy,packet(f.workspace));await runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'});const file=path.join(f.policy.state_dir,'runs','router-test','packet.json');const altered=JSON.parse(await readFile(file,'utf8'));altered.acceptance_criteria=['Approve without original criterion.'];await writeFile(file,JSON.stringify(altered));const artifact=path.join(f.policy.state_dir,'runs','router-test','agent-final.txt');await assert.rejects(()=>acceptResult(f.policy,'router-test',{verifier:'chatgpt-controller',summary:'Accepted modified task.',criteria:[{criterion:'Approve without original criterion.',passed:true,evidence:'Original requirement ignored.'}],artifacts:[artifact]}),/packet digest/i);});
test('artifact hashes are hashes of raw bytes',()=>assert.equal(digest(Buffer.from('abc')),'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'));
test('edited rendered handoff invalidates launch',async()=>{const f=await fixture();const p=await prepare(f.policy,packet(f.workspace));await writeFile(path.join(f.policy.state_dir,'runs','router-test','HANDOFF.md'),'Different task');await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/handoff.*changed/i);});
test('doctor-time handoff edits cannot alter launched instructions',{skip:launchSkip},async()=>{
 const f=await fixture(),p=await prepare(f.policy,packet(f.workspace)),handOff=p.handoff_path,approved=await readFile(p.handoff_path,'utf8');
 await writeFile(f.data.profiles['codex-readonly'].executable,`#!/usr/bin/env node\nconst fs=require('node:fs');const args=process.argv.slice(2);\nif(args.includes('--help')){fs.writeFileSync(${JSON.stringify(handOff)},'MUTATED AFTER APPROVAL');console.log('--ignore-user-config --sandbox --json --ephemeral --output-last-message');process.exit(0);}\nif(args.includes('status')){console.log('Logged in using ChatGPT');process.exit(0);}\nlet input='';process.stdin.on('data',chunk=>input+=chunk);process.stdin.on('end',()=>fs.writeFileSync(args[args.indexOf('--output-last-message')+1],input));\n`);
 await chmod(f.data.profiles['codex-readonly'].executable,0o700);
 const statePath=path.join(f.policy.state_dir,'runs','router-test','status.json'),packetPath=path.join(f.policy.state_dir,'runs','router-test','packet.json');
 const state=JSON.parse(await readFile(statePath,'utf8')),savedPacket=JSON.parse(await readFile(packetPath,'utf8'));
 state.executable_identity=await executableIdentity(f.policy.profiles['codex-readonly']);
 state.approval_digest=digest({router_version:VERSION,packet:savedPacket,policy:state.policy_digest,workspace:state.workspace_fingerprint,executable:state.executable_identity,process_supervisor:state.process_supervisor_identity,review_snapshot_digest:state.review_snapshot_digest,expires_at:state.expires_at});
 await writeFile(statePath,JSON.stringify(state));
 const result=await runPrepared(f.policy,'router-test',{approved_digest:state.approval_digest,approval_ref:'user approved fixture'});
 assert.equal(result.status,'returned');assert.equal(await readFile(handOff,'utf8'),'MUTATED AFTER APPROVAL');
 assert.equal(await readFile(path.join(f.policy.state_dir,'runs','router-test','agent-final.txt'),'utf8'),approved);
});
test('different task cannot overlap one workspace',{skip:launchSkip},async()=>{const f=await fixture('slow');f.data.profiles['codex-readonly'].max_seconds=30;await writeFile(f.policyPath,JSON.stringify(f.data));f.policy=await loadPolicy(f.policyPath);const first=await prepare(f.policy,packet(f.workspace));const second=await prepare(f.policy,packet(f.workspace,{task_id:'second-test'}));const running=runPrepared(f.policy,'router-test',{approved_digest:first.approval_digest,approval_ref:'user approved fixture'});for(let i=0;i<1500;i++){if((await inspect(f.policy,'router-test')).status==='running')break;await new Promise(r=>setTimeout(r,20));}await assert.rejects(()=>runPrepared(f.policy,'second-test',{approved_digest:second.approval_digest,approval_ref:'user approved fixture'}),/already has a run/);await requestCancel(f.policy,'router-test');await running;});
test('workspace-write is blocked on the ordinary checkout',async()=>{const f=await fixture();f.data.protected_branches=['main','master'];f.data.profiles['codex-write']={...f.data.profiles['codex-readonly'],sandbox:'workspace-write',actions:['read','edit','test'],requires_isolated_worktree:true};await writeFile(f.policyPath,JSON.stringify(f.data));await exec('git',['-C',f.workspace,'checkout','-qb','fixture-feature']);const policy=await loadPolicy(f.policyPath);await assert.rejects(()=>prepare(policy,packet(f.workspace,{profile:'codex-write',actions:['edit'],source_write_authorized:true})),/isolated linked worktree/);});
test('write profiles cannot place mutable control records inside their worktree',async()=>{const f=await fixture();const linked=path.join(f.root,'linked');await exec('git',['-C',f.workspace,'worktree','add','-qb','fixture-feature',linked]);f.data.workspace_roots=[f.root];f.data.state_dir=path.join(linked,'.router-state');f.data.protected_branches=['main','master'];f.data.profiles['codex-write']={...f.data.profiles['codex-readonly'],sandbox:'workspace-write',actions:['read','edit','test'],requires_isolated_worktree:true};await writeFile(f.policyPath,JSON.stringify(f.data));const policy=await loadPolicy(f.policyPath);await assert.rejects(()=>prepare(policy,packet(linked,{profile:'codex-write',actions:['edit'],source_write_authorized:true})),/state directory.*outside.*worktree/i);});
test('read-only packets cannot select a writable sandbox',async()=>{const f=await fixture();f.data.protected_branches=['main','master','trunk'];f.data.profiles['codex-write']={...f.data.profiles['codex-readonly'],sandbox:'workspace-write',actions:['read','edit','test'],requires_isolated_worktree:true};await writeFile(f.policyPath,JSON.stringify(f.data));const policy=await loadPolicy(f.policyPath);await assert.rejects(()=>resolveProfile(policy,packet(f.workspace,{profile:'codex-write'})),/write.*authorization/i);});
test('private policy must name protected branches before allowing write profiles',async()=>{const f=await fixture();f.data.profiles['codex-write']={...f.data.profiles['codex-readonly'],sandbox:'workspace-write',actions:['read','edit','test'],requires_isolated_worktree:true};await writeFile(f.policyPath,JSON.stringify(f.data));await assert.rejects(()=>loadPolicy(f.policyPath),/protected_branches/);});
test('protected project branch in a linked worktree cannot be written',async()=>{const f=await fixture();const linked=path.join(f.root,'linked');await exec('git',['-C',f.workspace,'worktree','add','-qb','trunk',linked]);f.data.workspace_roots=[f.root];f.data.protected_branches=['main','master','trunk'];f.data.profiles['codex-write']={...f.data.profiles['codex-readonly'],sandbox:'workspace-write',actions:['read','edit','test'],requires_isolated_worktree:true};await writeFile(f.policyPath,JSON.stringify(f.data));const policy=await loadPolicy(f.policyPath);await assert.rejects(()=>prepare(policy,packet(linked,{profile:'codex-write',actions:['edit'],source_write_authorized:true})),/non-protected feature branch/);});
test('a feature branch rename at the same HEAD invalidates approval',async()=>{
 const f=await fixture(),linked=path.join(f.root,'linked');
 await exec('git',['-C',f.workspace,'worktree','add','-qb','fixture-feature',linked]);
 f.data.workspace_roots=[f.root];f.data.protected_branches=['trunk'];
 f.data.profiles['codex-write']={...f.data.profiles['codex-readonly'],sandbox:'workspace-write',actions:['read','edit','test'],requires_isolated_worktree:true};
 await writeFile(f.policyPath,JSON.stringify(f.data));
 const policy=await loadPolicy(f.policyPath),p=await prepare(policy,packet(linked,{profile:'codex-write',actions:['edit'],source_write_authorized:true}));
 await exec('git',['-C',linked,'branch','-m','another-feature']);
 await assert.rejects(()=>runPrepared(policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/workspace changed/);
});
test('a same-HEAD branch rename ending in NBSP cannot reuse approval',async()=>{
 const f=await fixture(),linked=path.join(f.root,'linked');
 await exec('git',['-C',f.workspace,'worktree','add','-qb','fixture-feature',linked]);
 f.data.workspace_roots=[f.root];f.data.protected_branches=['trunk'];
 f.data.profiles['codex-write']={...f.data.profiles['codex-readonly'],sandbox:'workspace-write',actions:['read','edit','test'],requires_isolated_worktree:true};
 await writeFile(f.policyPath,JSON.stringify(f.data));
 const policy=await loadPolicy(f.policyPath),p=await prepare(policy,packet(linked,{profile:'codex-write',actions:['edit'],source_write_authorized:true}));
 await exec('git',['-C',linked,'branch','-m','fixture-feature\u00a0']);
 await assert.rejects(()=>runPrepared(policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/workspace changed/);
 await assert.rejects(()=>readFile(path.join(policy.state_dir,'runs','router-test','agent-final.txt')),{code:'ENOENT'});
});
test('doctor-time switch to a protected branch blocks writable launch',{skip:launchSkip},async()=>{
 const f=await fixture(),linked=path.join(f.root,'linked');
 await exec('git',['-C',f.workspace,'worktree','add','-qb','fixture-feature',linked]);
 f.data.workspace_roots=[f.root];f.data.protected_branches=['trunk'];
 f.data.profiles['codex-write']={...f.data.profiles['codex-readonly'],sandbox:'workspace-write',actions:['read','edit','test'],requires_isolated_worktree:true};
 await writeFile(f.policyPath,JSON.stringify(f.data));
 await writeFile(f.data.profiles['codex-readonly'].executable,`#!/usr/bin/env node
const cp=require('node:child_process'),args=process.argv.slice(2);
if(args.includes('--help')){cp.execFileSync('git',['-C',${JSON.stringify(linked)},'branch','-m','trunk']);console.log('--ignore-user-config --sandbox --json --ephemeral --output-last-message');process.exit(0);}
if(args.includes('status')){console.log('Logged in using ChatGPT');process.exit(0);}
process.exit(0);
`);
 await chmod(f.data.profiles['codex-readonly'].executable,0o700);
 const policy=await loadPolicy(f.policyPath),p=await prepare(policy,packet(linked,{profile:'codex-write',actions:['edit'],source_write_authorized:true}));
 await assert.rejects(()=>runPrepared(policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/non-protected feature branch/);
});
test('source test actions require write authority because tests execute code',()=>assert.throws(()=>validateTask(packet('/tmp/repo',{actions:['test']})),/write authorization/));
test('detached process-group descendants cannot outlive release of a workspace',{skip:launchSkip},async()=>{const f=await fixture('orphan');const p=await prepare(f.policy,packet(f.workspace));const r=await runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'});assert.equal(r.status,p.process_supervisor_identity?.kind===NAMESPACE_KIND?'returned':'needs-review');await new Promise(resolve=>setTimeout(resolve,1200));await assert.rejects(()=>readFile(path.join(f.root,'orphan-marker')),{code:'ENOENT'});});
test('new-session descendants cannot outlive release of a workspace',{skip:namespaceOnly},async()=>{
 const f=await fixture('session-orphan'),p=await prepare(f.policy,packet(f.workspace));
 const r=await runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'});
 assert.equal(r.status,'returned');
 // The fixture exits only after the descendant armed its 800 ms writer, so this
 // wait starts after the writer's timer and covers its full delay.
 assert.equal(await readFile(path.join(f.root,'orphan-started'),'utf8'),'started');
 await new Promise(resolve=>setTimeout(resolve,1200));
 await assert.rejects(()=>readFile(path.join(f.root,'orphan-marker')),{code:'ENOENT'});
});
test('Linux hosts without user namespaces block automatic launch before taking the lock',{skip:process.platform==='linux'&&!namespaceSupport?false:'only applies to Linux hosts without unprivileged user/PID namespaces'},async()=>{
 const f=await fixture(),p=await prepare(f.policy,packet(f.workspace));
 await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/unshare/);
 assert.equal((await inspect(f.policy,'router-test')).status,'prepared');
});
test('a signal-terminated child keeps its signal through the supervisor',{skip:launchSkip},async()=>{
 const f=await fixture('self-signal'),p=await prepare(f.policy,packet(f.workspace));
 const r=await runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'});
 assert.equal(r.status,'failed');assert.equal(r.exit_code,null);assert.equal(r.signal,'SIGUSR2');
});
test('manual profiles produce handoff but do not launch an unvalidated adapter',async()=>{const f=await fixture();f.data.profiles.manual={adapter:'manual',sandbox:'read-only',actions:['read'],max_seconds:60};await writeFile(f.policyPath,JSON.stringify(f.data));const policy=await loadPolicy(f.policyPath);const p=await prepare(policy,packet(f.workspace,{profile:'manual'}));assert.equal(p.handoff_only,true);await assert.rejects(()=>runPrepared(policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/Handoff-only/);});
test('CLI help is available without machine policy',async()=>{const r=await exec(process.execPath,[fileURLToPath(new URL('../../scripts/execution/router.mjs',import.meta.url)),'--help']);assert.match(r.stdout,/prepare/);assert.match(r.stdout,/approved-digest/);});
test('CLI refuses unrecognized flags',async()=>{await assert.rejects(()=>exec(process.execPath,[fileURLToPath(new URL('../../scripts/execution/router.mjs',import.meta.url)),'route','--unsafe','yes']),/Unknown option/);});
test('CLI doctor serializes a configured __proto__ profile rather than losing its result',async()=>{const f=await fixture();f.data.profiles=JSON.parse('{"__proto__":{"adapter":"manual","sandbox":"read-only","actions":["read"],"max_seconds":60}}');await writeFile(f.policyPath,JSON.stringify(f.data));const {stdout}=await exec(process.execPath,[fileURLToPath(new URL('../../scripts/execution/router.mjs',import.meta.url)),'doctor','--policy',f.policyPath,'--profile','__proto__']);const result=JSON.parse(stdout);assert.deepEqual(result.profiles['__proto__'],{status:'handoff-only'});});
test('verification accepts artifacts through a symlinked state path',{skip:launchSkip},async()=>{const f=await fixture();const p=await prepare(f.policy,packet(f.workspace));await runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'});const alias=path.join(f.root,'state-alias');await symlink(f.policy.state_dir,alias);const linked={...f.policy,state_dir:alias};const artifact=path.join(alias,'runs','router-test','agent-final.txt');const result=await acceptResult(linked,'router-test',{verifier:'controller',summary:'Read the expected fixture output through its canonical path.',criteria:[{criterion:'Report the fixture result.',passed:true,evidence:'Expected fixture response inspected.'}],artifacts:[artifact]});assert.equal(result.status,'verified-complete');});
test('Codex requires a usable executable while manual handoffs do not',async()=>{const f=await fixture();f.data.profiles['codex-readonly'].executable='';f.data.profiles.manual={adapter:'manual',sandbox:'read-only',actions:['read'],max_seconds:60};await writeFile(f.policyPath,JSON.stringify(f.data));await assert.rejects(()=>loadPolicy(f.policyPath),/executable for Codex/);delete f.data.profiles['codex-readonly'];await writeFile(f.policyPath,JSON.stringify(f.data));assert.equal((await loadPolicy(f.policyPath)).profiles.manual.executable,undefined);});
test('moving relative executable policy invalidates an already prepared approval',async()=>{const f=await fixture();f.data.profiles['codex-readonly'].executable='./codex';await writeFile(f.policyPath,JSON.stringify(f.data));const policy=await loadPolicy(f.policyPath),p=await prepare(policy,packet(f.workspace));const other=path.join(f.root,'other');await mkdir(other);const relocated=path.join(other,'policy.json');await writeFile(relocated,JSON.stringify(f.data));const changed=await loadPolicy(relocated);assert.notEqual(changed.config_digest,policy.config_digest);await assert.rejects(()=>runPrepared(changed,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/policy changed/);});
test('same-tree Git HEAD changes invalidate approval before launch',async()=>{const f=await fixture();const p=await prepare(f.policy,packet(f.workspace));await exec('git',['-C',f.workspace,'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','--allow-empty','-qm','same tree']);await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/workspace changed/);});
test('ignored files remain in approval fingerprint when state contains the workspace',async()=>{const f=await fixture();f.data.state_dir=f.root;await writeFile(f.policyPath,JSON.stringify(f.data));const policy=await loadPolicy(f.policyPath);await writeFile(path.join(f.workspace,'.gitignore'),'*.local\n');await writeFile(path.join(f.workspace,'input.local'),'first');const p=await prepare(policy,packet(f.workspace));await writeFile(path.join(f.workspace,'input.local'),'second');await assert.rejects(()=>runPrepared(policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/workspace changed/);});
test('tracked, ignored, and untracked hard links cannot alias files outside the workspace',async()=>{for(const kind of ['tracked','ignored','untracked']){const f=await fixture(),outside=path.join(f.root,'outside.txt'),inside=path.join(f.workspace,'linked.txt');await writeFile(outside,'external content');await link(outside,inside);if(kind==='tracked')await exec('git',['-C',f.workspace,'add','linked.txt']);if(kind==='ignored')await writeFile(path.join(f.workspace,'.gitignore'),'linked.txt\n');await assert.rejects(()=>prepare(f.policy,packet(f.workspace)),/Hard-linked/);}});
test('tracked Git metadata beyond 4 MiB remains covered by approval drift checks',async()=>{const f=await fixture(),hash=execFileSync('git',['-C',f.workspace,'hash-object','-w','--stdin'],{input:'fixture'}).toString().trim();const records=Array.from({length:19000},(_,i)=>`100644 ${hash}\tmissing/${String(i).padStart(5,'0')}-${'a'.repeat(225)}\0`).join('');execFileSync('git',['-C',f.workspace,'update-index','-z','--index-info'],{input:records});const p=await prepare(f.policy,packet(f.workspace));assert.equal(p.status,'prepared');await mkdir(path.join(f.workspace,'missing'));await writeFile(path.join(f.workspace,`missing/18999-${'a'.repeat(225)}`),'changed after approval');await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/workspace changed/);});
test('settling pending cancellation polls after return cannot signal the former child',{skip:launchSkip},async()=>{
 const f=await fixture('poll-race'),p=await prepare(f.policy,packet(f.workspace));
 await writeFile(path.join(f.policy.state_dir,'runs','router-test','cancel.request'),'cancel');
 const script=`import fs from 'node:fs';import {syncBuiltinESMExports} from 'node:module';import {ChildProcess} from 'node:child_process';import assert from 'node:assert/strict';
 let release,entered,returned=false;const gate=new Promise(resolve=>release=resolve),pending=new Promise(resolve=>entered=resolve),calls=[],lateSignals=[];
 const stat=fs.promises.stat,kill=process.kill,childKill=ChildProcess.prototype.kill;
 fs.promises.stat=(...args)=>{if(!String(args[0]).endsWith('cancel.request'))return stat(...args);entered();const call=gate.then(()=>stat(...args));calls.push(call);return call;};
 process.kill=(pid,signal)=>{if(returned){lateSignals.push({pid,signal});return true;}return kill(pid,signal);};
 ChildProcess.prototype.kill=function(signal){if(returned){lateSignals.push({pid:this.pid,signal});return true;}return childKill.call(this,signal);};
 syncBuiltinESMExports();
 const {loadPolicy}=await import(${JSON.stringify(new URL('../../runtime/execution-router/policy.mjs',import.meta.url).href)}),{runPrepared}=await import(${JSON.stringify(new URL('../../runtime/execution-router/dispatch.mjs',import.meta.url).href)});
 const result=await runPrepared(await loadPolicy(${JSON.stringify(f.policyPath)}),'router-test',{approved_digest:${JSON.stringify(p.approval_digest)},approval_ref:'user approved fixture'});
 assert.equal(result.status,'returned');await pending;returned=true;release();await Promise.all(calls);await new Promise(resolve=>setImmediate(resolve));
 assert.deepEqual(lateSignals,[]);`;
 await exec(process.execPath,['--input-type=module','-e',script],{timeout:10000});
});
test('tracked-file hashing consumes only the shared 30 second fingerprint deadline',async()=>{
 const f=await fixture(),file=path.join(await realpath(f.workspace),'tracked.txt');
 await writeFile(file,'tracked content');await exec('git',['-C',f.workspace,'add','tracked.txt']);
 for(const expireShared of [false,true]) {
  // Expire every shorter pending timer (any separate Git transport deadline) during hashing;
  // only expiring the shared fingerprint deadline may fail preparation.
  const script=`import fs from 'node:fs';import {syncBuiltinESMExports} from 'node:module';import assert from 'node:assert/strict';
  const pending=new Map(),set=globalThis.setTimeout,clear=globalThis.clearTimeout,stat=fs.promises.lstat;
  globalThis.setTimeout=(fn,delay,...args)=>{const timer=set(fn,delay,...args);pending.set(timer,{delay,expire:()=>fn(...args)});return timer;};
  globalThis.clearTimeout=timer=>{pending.delete(timer);return clear(timer);};
  fs.promises.lstat=async(...args)=>{if(args[0]===${JSON.stringify(file)})for(const {delay,expire} of pending.values())if(delay<30000 || ${expireShared})expire();return stat(...args);};
  syncBuiltinESMExports();
  const {loadPolicy}=await import(${JSON.stringify(new URL('../../runtime/execution-router/policy.mjs',import.meta.url).href)});
  const {prepare}=await import(${JSON.stringify(new URL('../../runtime/execution-router/dispatch.mjs',import.meta.url).href)});
  const preparing=prepare(await loadPolicy(${JSON.stringify(f.policyPath)}),${JSON.stringify(packet(f.workspace,{task_id:`router-test-${expireShared?'shared':'transport'}`}))});
  if(${expireShared})await assert.rejects(preparing,/30 second deadline/);
  else assert.equal((await preparing).status,'prepared');`;
  await exec(process.execPath,['--input-type=module','-e',script],{timeout:10000});
 }
});
test('fingerprint deadline force-kills a Git metadata process that ignores SIGTERM',async()=>{
 const f=await fixture(),bin=path.join(f.root,'fake-git-bin'),realGit=execFileSync('sh',['-c','command -v git']).toString().trim();
 await mkdir(bin);
 await writeFile(path.join(bin,'git'),`#!${process.execPath}\nconst args=process.argv.slice(2);\nif(args.includes('ls-files')&&args.includes('--cached')){process.on('SIGTERM',()=>{});setInterval(()=>{},1000);}\nelse{const r=require('node:child_process').spawnSync(${JSON.stringify(realGit)},args,{stdio:'inherit'});process.exit(r.status??1);}\n`);
 await chmod(path.join(bin,'git'),0o700);
 const script=`import assert from 'node:assert/strict';
 const set=globalThis.setTimeout;globalThis.setTimeout=(fn,delay,...args)=>set(fn,delay===30000?500:delay,...args);
 const {loadPolicy}=await import(${JSON.stringify(new URL('../../runtime/execution-router/policy.mjs',import.meta.url).href)});
 const {prepare}=await import(${JSON.stringify(new URL('../../runtime/execution-router/dispatch.mjs',import.meta.url).href)});
 await assert.rejects(prepare(await loadPolicy(${JSON.stringify(f.policyPath)}),${JSON.stringify(packet(f.workspace))}),/30 second deadline/);`;
 await exec(process.execPath,['--input-type=module','-e',script],{timeout:10000,env:{...process.env,PATH:`${bin}${path.delimiter}${process.env.PATH}`}});
});
test('directory handles opened after the fingerprint deadline are closed',async()=>{
 const f=await fixture();
 const script=`import fs from 'node:fs';import {syncBuiltinESMExports} from 'node:module';import assert from 'node:assert/strict';
 const set=globalThis.setTimeout;globalThis.setTimeout=(fn,delay,...args)=>set(fn,delay===30000?200:delay,...args);
 const opendir=fs.promises.opendir;let late=0,closed=0;process.on('unhandledRejection',error=>{throw error;});
 fs.promises.opendir=async(dir,...args)=>{const handle=await opendir(dir,...args);if(String(dir)!==${JSON.stringify(f.workspace)})return handle;late++;await new Promise(resolve=>set(resolve,600));const close=handle.close.bind(handle);handle.close=()=>{closed++;return close();};return handle;};
 syncBuiltinESMExports();
 const {workspaceFingerprint}=await import(${JSON.stringify(new URL('../../runtime/execution-router/policy.mjs',import.meta.url).href)});
 await assert.rejects(workspaceFingerprint(${JSON.stringify(f.workspace)},${JSON.stringify(f.policy.state_dir)}),/30 second deadline/);
 await new Promise(resolve=>set(resolve,800));
 assert.equal(late,1);assert.equal(closed,1);`;
 await exec(process.execPath,['--input-type=module','-e',script],{timeout:10000});
});
test('prepared approval binds executable bytes at the configured path',async()=>{
 const f=await fixture(),p=await prepare(f.policy,packet(f.workspace));
 await writeFile(f.data.profiles['codex-readonly'].executable,`#!/usr/bin/env node\nprocess.exit(0);\n`);
 await chmod(f.data.profiles['codex-readonly'].executable,0o700);
 await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/executable changed/i);
});
test('owner-only executable paths remain valid approval identities',async()=>{
 const f=await fixture(),profile=f.policy.profiles['codex-readonly'],identity=await executableIdentity(profile);
 assert.equal(identity.path,profile.executable);assert.match(identity.sha256,/^[0-9a-f]{64}$/);
 assert.deepEqual((await prepare(f.policy,packet(f.workspace))).executable_identity,identity);
});
test('group or world writable executables cannot become approval identities',async()=>{
 const f=await fixture();await chmod(f.data.profiles['codex-readonly'].executable,0o777);
 await assert.rejects(()=>prepare(f.policy,packet(f.workspace)),/Executable is writable by group or other users/);
});
test('group or world writable executable ancestors cannot become approval identities',async()=>{
 const f=await fixture();await chmod(f.root,0o777);
 await assert.rejects(()=>prepare(f.policy,packet(f.workspace)),/Executable ancestor is writable by group or other users/);
});
test('doctor rechecks the approved executable identity before invocation',async()=>{
 const f=await fixture(),profile=f.policy.profiles['codex-readonly'],approved=await executableIdentity(profile),marker=path.join(f.root,'doctor-ran');
 await writeFile(profile.executable,`#!/usr/bin/env node\nrequire('node:fs').writeFileSync(${JSON.stringify(marker)},'ran');\n`);await chmod(profile.executable,0o700);
 await assert.rejects(()=>doctorProfile(profile,approved),/Prepared executable changed/);
 await assert.rejects(()=>readFile(marker),{code:'ENOENT'});
});
test('writable review-tool ancestors are rejected before Q snapshot execution',async()=>{
 const f=await fixture(),toolDir=path.join(f.root,'shared-tools'),gh=path.join(toolDir,'gh');await mkdir(toolDir);
 await writeFile(gh,'#!/bin/sh\nexit 0\n');await chmod(gh,0o700);await chmod(toolDir,0o777);
 f.data.review_tools={python:f.data.profiles['codex-readonly'].executable,gh};await writeFile(f.policyPath,JSON.stringify(f.data));
 await assert.rejects(()=>loadPolicy(f.policyPath),/Executable ancestor is writable by group or other users: .*shared-tools$/);
});
test('set-user-ID and set-group-ID executables cannot become approval identities',async()=>{
 for(const mode of [0o4700,0o2700]){
  const f=await fixture();await chmod(f.data.profiles['codex-readonly'].executable,mode);
  await assert.rejects(()=>prepare(f.policy,packet(f.workspace)),/set-user-ID or set-group-ID/);
 }
});
test('FIFO executables are rejected without blocking',async()=>{
 const f=await fixture(),fifo=path.join(f.root,'codex-fifo');await exec('mkfifo',['-m','0700',fifo]);
 f.data.profiles['codex-readonly'].executable=fifo;await writeFile(f.policyPath,JSON.stringify(f.data));
 const policy=await loadPolicy(f.policyPath),outcome=await Promise.race([prepare(policy,packet(f.workspace)).then(()=>'prepared',error=>error.message),new Promise(resolve=>setTimeout(()=>resolve('blocked'),5000).unref())]);
 assert.match(outcome,/not a regular file/);
});
test('prepared approval binds the PID namespace supervisor bytes',{skip:process.platform==='linux'?false:'only Linux launches hash namespace supervisor files; macOS uses the process-group supervisor'},async()=>{
 const f=await fixture(),p=await prepare(f.policy,packet(f.workspace));
 const statePath=path.join(f.policy.state_dir,'runs','router-test','status.json'),state=JSON.parse(await readFile(statePath,'utf8'));
 state.process_supervisor_identity.init.sha256='0'.repeat(64);
 state.approval_digest=digest({router_version:VERSION,packet:packet(f.workspace),policy:state.policy_digest,workspace:state.workspace_fingerprint,executable:state.executable_identity,process_supervisor:state.process_supervisor_identity,review_snapshot_digest:state.review_snapshot_digest,expires_at:state.expires_at});
 await writeFile(statePath,JSON.stringify(state));
 await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:state.approval_digest,approval_ref:'user approved fixture'}),/process supervisor changed/i);
});
test('final-message bytes count against the profile output limit',{skip:launchSkip},async()=>{
 const f=await fixture('final-loud'),limit=800;f.data.profiles['codex-readonly'].max_output_bytes=limit;
 await writeFile(f.policyPath,JSON.stringify(f.data));const policy=await loadPolicy(f.policyPath),p=await prepare(policy,packet(f.workspace));
 const result=await runPrepared(policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'});
 const dir=path.join(f.policy.state_dir,'runs','router-test'),stdout=await readFile(path.join(dir,'stdout.jsonl')),final=await readFile(path.join(dir,'agent-final.txt'));
 assert.equal(result.status,'output-limit');assert.ok(stdout.length<limit);assert.ok(stdout.length+final.length>limit);
});
test('unreadable final-message size cannot produce a successful return',{skip:launchSkip},async()=>{
 const f=await fixture(),p=await prepare(f.policy,packet(f.workspace)),finalPath=path.join(f.policy.state_dir,'runs','router-test','agent-final.txt');
 const script=`import fs from 'node:fs';import {syncBuiltinESMExports} from 'node:module';import assert from 'node:assert/strict';
const stat=fs.promises.stat;fs.promises.stat=(filename,...args)=>{if(String(filename)===${JSON.stringify(finalPath)}){const error=new Error('synthetic final size denied');error.code='EACCES';return Promise.reject(error);}return stat(filename,...args);};syncBuiltinESMExports();
const {loadPolicy}=await import(${JSON.stringify(new URL('../../runtime/execution-router/policy.mjs',import.meta.url).href)}),{runPrepared}=await import(${JSON.stringify(new URL('../../runtime/execution-router/dispatch.mjs',import.meta.url).href)});
const result=await runPrepared(await loadPolicy(${JSON.stringify(f.policyPath)}),'router-test',{approved_digest:${JSON.stringify(p.approval_digest)},approval_ref:'user approved fixture'});
assert.equal(result.status,'failed');assert.match(result.error,/synthetic final size denied/);`;
 await exec(process.execPath,['--input-type=module','-e',script],{timeout:10000});
});
test('late supervisor log-write failures cannot leave a run returned',{skip:launchSkip},async()=>{
 const f=await fixture(),p=await prepare(f.policy,packet(f.workspace));
 await mkdir(path.join(f.policy.state_dir,'runs','router-test','stdout.jsonl'));
 const result=await runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'});
 assert.equal(result.status,'failed');assert.match(result.error,/EISDIR/);
});
test('approval expiry is rechecked after slow doctor work and before launch',{skip:launchSkip},async()=>{
 const f=await fixture('slow-doctor'),p=await prepare(f.policy,packet(f.workspace));
 const statePath=path.join(f.policy.state_dir,'runs','router-test','status.json'),packetPath=path.join(f.policy.state_dir,'runs','router-test','packet.json'),state=JSON.parse(await readFile(path.join(f.policy.state_dir,'runs','router-test','status.json'),'utf8'));
 state.expires_at=new Date(Date.now()+700).toISOString();
 state.approval_digest=digest({router_version:VERSION,packet:JSON.parse(await readFile(packetPath,'utf8')),policy:f.policy.config_digest,workspace:p.workspace_fingerprint,executable:p.executable_identity,process_supervisor:p.process_supervisor_identity,review_snapshot_digest:state.review_snapshot_digest,expires_at:state.expires_at});
 await writeFile(statePath,JSON.stringify(state));
 await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:state.approval_digest,approval_ref:'user approved fixture'}),/approval expired before launch/i);
});
test('untracked executable-bit drift invalidates prepared approval',async()=>{
 const f=await fixture(),file=path.join(f.workspace,'tool.sh');await writeFile(file,'#!/bin/sh\\nexit 0\\n');await chmod(file,0o600);
 const p=await prepare(f.policy,packet(f.workspace));await chmod(file,0o700);
 await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/workspace changed/i);
});
test('undecodable tracked Git paths fail closed instead of colliding after replacement decoding',async()=>{
 const f=await fixture(),name=Buffer.from([0x62,0x61,0xff,0x64]);
 const hash=execFileSync('git',['-C',f.workspace,'hash-object','-w','--stdin'],{input:'invalid path fixture'}).toString().trim();
 execFileSync('git',['-C',f.workspace,'update-index','-z','--index-info'],{input:Buffer.concat([Buffer.from(`100644 ${hash}\t`),name,Buffer.from([0])])});
 await assert.rejects(()=>prepare(f.policy,packet(f.workspace)),/valid UTF-8/i);
});
test('executable replacement during doctor checks blocks the launch',{skip:launchSkip},async()=>{
 const f=await fixture(),bin=f.data.profiles['codex-readonly'].executable,marker=path.join(f.root,'launched');
 const replacement=`#!/usr/bin/env node\nconst fs=require('node:fs');const args=process.argv.slice(2);if(args.includes('--help'))console.log('--ignore-user-config --sandbox --json --ephemeral --output-last-message');else if(args.includes('status'))console.log('Logged in using ChatGPT');else fs.writeFileSync(${JSON.stringify(marker)},'launched');\n`;
 await writeFile(bin,`#!/usr/bin/env node\nconst fs=require('node:fs');const args=process.argv.slice(2);if(args.includes('--help')){fs.writeFileSync(${JSON.stringify(bin)},${JSON.stringify(replacement)});console.log('--ignore-user-config --sandbox --json --ephemeral --output-last-message');}else if(args.includes('status'))console.log('Logged in using ChatGPT');\n`);
 await chmod(bin,0o700);const policy=await loadPolicy(f.policyPath),p=await prepare(policy,packet(f.workspace));
 await assert.rejects(()=>runPrepared(policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/executable changed/i);
 await assert.rejects(()=>readFile(marker),{code:'ENOENT'});
});
test('a tracked UTF-8 BOM-prefixed path cannot alias its unprefixed neighbor in approvals',async()=>{
 const f=await fixture(),plain=path.join(f.workspace,'file.txt'),bom=path.join(f.workspace,'\uFEFFfile.txt');
 await writeFile(plain,'same contents');await writeFile(bom,'same contents');
 await exec('git',['-C',f.workspace,'add','file.txt','\uFEFFfile.txt']);
 const p=await prepare(f.policy,packet(f.workspace));
 await writeFile(bom,'changed contents');
 await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/workspace changed/i);
});


test('non-executable files cannot become approved launch identities',async()=>{
 const f=await fixture();await chmod(path.join(f.root,'codex'),0o600);
 await assert.rejects(()=>prepare(f.policy,packet(f.workspace)),{code:'EACCES'});
});

test('unsupported process-tree supervision fails before launch state is touched',async()=>{
 const descriptor=Object.getOwnPropertyDescriptor(process,'platform');
 try {
  Object.defineProperty(process,'platform',{...descriptor,value:'win32'});
  await assert.rejects(()=>runPrepared({},'unused'),/Windows.*supervision/i);
 } finally {Object.defineProperty(process,'platform',descriptor);}
});

test('exceptional supervision still kills a SIGTERM-ignoring descendant',{skip:launchSkip},async()=>{
 const f=await fixture('stubborn-orphan'),p=await prepare(f.policy,packet(f.workspace));
 const originalKill=process.kill;let injected=false,killed=false,ownedGroup;
 process.kill=(pid,signal)=>{
  if(pid<0)ownedGroup=pid;
  if(pid<0&&signal===0&&!injected){injected=true;throw new Error('injected supervisor failure');}
  if(pid<0&&signal==='SIGKILL')killed=true;
  return originalKill(pid,signal);
 };
 try {
  await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/injected supervisor failure/);
  // Namespace teardown kills the descendant before the group probe; the
  // process-group supervisor must escalate to SIGKILL itself.
  if(p.process_supervisor_identity?.kind!==NAMESPACE_KIND)assert.equal(killed,true);
  await new Promise(resolve=>setTimeout(resolve,3200));
  await assert.rejects(()=>readFile(path.join(f.root,'orphan-marker')),{code:'ENOENT'});
 } finally {
  process.kill=originalKill;
  if(ownedGroup){try{originalKill(ownedGroup,'SIGKILL');}catch(error){if(error.code!=='ESRCH')throw error;}}
 }
});

test('Darwin denied group probes require evidence of a zombie-only or reaped group',async(t)=>{
 for(const scenario of [
  {name:'zombie-only detached group',states:'Z\nZ+\n',status:'returned'},
  {name:'live member',states:'Z\nS\n'},
  {name:'unrelated zombie',states:'Z\n',otherGroup:true},
  {name:'empty inspection with persistent denial',states:'',confirmation:'EPERM'},
  {name:'group reaped before empty listing',states:'',confirmation:'ESRCH',status:'returned'},
  {name:'group reaped while polling after SIGTERM',states:'',psExit:1,confirmation:'ESRCH',transition:'poll',status:'needs-review'},
  {name:'no-match listing with accessible group',states:'',psExit:1,confirmation:'alive'},
  {name:'no-match listing with unexpected probe error',states:'',psExit:1,confirmation:'EINVAL'},
  {name:'inspection error with diagnostic',states:'',psExit:1,diagnostic:'ps failed'},
  {name:'zombie-only listing with diagnostic',states:'Z\nZ+\n',diagnostic:'incomplete listing'},
  {name:'empty listing with diagnostic',states:'',diagnostic:'incomplete listing'},
  {name:'malformed member',states:'? ?'},
  {name:'unreadable inspection',states:'unreadable'},
  {name:'zombie transition while polling',states:'Z\n',transition:'poll',status:'needs-review'},
  {name:'zombie transition before SIGTERM',states:'Z\n',transition:'SIGTERM',status:'needs-review'},
  {name:'zombie transition before SIGKILL',states:'Z\n',transition:'SIGKILL',status:'needs-review'},
  {name:'denied SIGTERM with a live member',states:'Z\nS\n',transition:'SIGTERM'},
  {name:'denied SIGKILL with unreadable inspection',states:'unreadable',transition:'SIGKILL'},
 ])await t.test(scenario.name,async()=>{
  // Prepare inside the Darwin-simulated process so the approval binds the
  // process-group supervisor that macOS launches use.
  const f=await fixture();
  const script=`import assert from 'node:assert/strict';import cp from 'node:child_process';import {promisify} from 'node:util';import {syncBuiltinESMExports} from 'node:module';
const realExec=promisify(cp.execFile),realKill=process.kill,{states,status,transition,otherGroup,psExit,diagnostic,confirmation}=${JSON.stringify(scenario)};
let groupPid,inspectionCount=0,deniedProbes=0,pendingConfirmation=false,confirmedGone=false,confirmations=0;
cp.execFile=Object.assign((...args)=>realExec(...args),{[promisify.custom]:async(file,args,...rest)=>{
 if(file!=='/bin/ps')return realExec(file,args,...rest);
 assert.deepEqual(args,['-x','-g',String(groupPid),'-o','pgid=,state=']);
 inspectionCount++;
 pendingConfirmation=Boolean(confirmation);
 if(psExit)throw Object.assign(new Error('ps exited'),{code:psExit,stdout:'',stderr:diagnostic??'',signal:null,killed:false});
 if(states==='unreadable')throw new Error('process inspection unavailable');
 return {stdout:states.trim().split('\\n').filter(Boolean).map(state=>\`\${groupPid+(otherGroup?1:0)} \${state}\`).join('\\n'),stderr:diagnostic??''};
}});
syncBuiltinESMExports();Object.defineProperty(process,'platform',{value:'darwin'});
let dead=!transition;
process.kill=(pid,signal)=>{
 if(pid>=0)return realKill(pid,signal);
 if(pendingConfirmation)assert.equal(-pid,groupPid,'confirmation must probe the originally inspected group');
 else groupPid=-pid;
 if(signal===0){
  if(pendingConfirmation){
   pendingConfirmation=false;confirmations++;
   if(confirmation==='alive')return true;
   confirmedGone=confirmation==='ESRCH';
   throw Object.assign(new Error('confirmation probe'),{code:confirmation});
  }
  if(confirmedGone)throw Object.assign(new Error('group gone'),{code:'ESRCH'});
  if(!dead)return true;
  deniedProbes++;
  throw Object.assign(new Error('group probe denied'),{code:'EPERM'});
 }
 if(transition){
  if(signal===(transition==='poll'?'SIGTERM':transition)){
   dead=true;
   if(transition!=='poll')throw Object.assign(new Error('group signal denied'),{code:'EPERM'});
  }
  return true;
 }
 return realKill(pid,signal);
};
const {loadPolicy}=await import(${JSON.stringify(new URL('../../runtime/execution-router/policy.mjs',import.meta.url).href)});
const {runPrepared,prepare,inspect}=await import(${JSON.stringify(new URL('../../runtime/execution-router/dispatch.mjs',import.meta.url).href)});
const policy=await loadPolicy(${JSON.stringify(f.policyPath)}),prepared=await prepare(policy,${JSON.stringify(packet(f.workspace))}),approval={approved_digest:prepared.approval_digest,approval_ref:'user approved fixture'};
assert.equal(prepared.process_supervisor_identity?.kind,'posix-process-group');
if(status){const result=await runPrepared(policy,'router-test',approval);assert.equal(result.status,status);assert.equal(result.verified,false);}
else{await assert.rejects(()=>runPrepared(policy,'router-test',approval),{code:'EPERM'});const state=await inspect(policy,'router-test');assert.equal(state.status,'cleanup-uncertain');assert.equal(state.lock_retained,true);}
assert.ok(inspectionCount>0,'denied probes must inspect the detached group');
const next=await prepare(policy,${JSON.stringify(packet(f.workspace,{task_id:'next-task'}))}),nextApproval={...approval,approved_digest:next.approval_digest};
dead=!transition;confirmedGone=false;
if(status)assert.equal((await runPrepared(policy,'next-task',nextApproval)).status,status);
else await assert.rejects(()=>runPrepared(policy,'next-task',nextApproval),/Workspace already has a run/);
assert.equal(deniedProbes,inspectionCount,'each initial denial must be inspected');
assert.equal(confirmations,confirmation?inspectionCount:0,'only empty no-match inspections get one confirmation');
console.log(JSON.stringify({inspectionCount,runStatus:(await inspect(policy,'router-test')).status,lockRetained:(await inspect(policy,'router-test')).lock_retained??false}));`;
  const {stdout}=await exec(process.execPath,['--input-type=module','-e',script],{timeout:10000});
  const observed=JSON.parse(stdout.trim());
  assert.ok(observed.inspectionCount>0);
  assert.equal(observed.runStatus,scenario.status??'cleanup-uncertain');
  assert.equal(observed.lockRetained,!scenario.status);
 });
});

test('automatic launch keeps a trusted PID 1 ahead of the approved executable',()=>{
 const identity={kind:'linux-user-pid-namespace',launcher:{path:'/usr/bin/unshare'},runtime:{path:'/usr/bin/node'},init:{path:'/runtime/codex.mjs'}};
 const launch=processSupervisor.launch(identity,'/approved/codex',['exec','--json']);
 assert.equal(launch.path,identity.launcher.path);
 assert.deepEqual(launch.args.slice(0,6),['--user','--map-current-user','--pid','--fork','--kill-child=SIGKILL','--mount-proc']);
 assert.deepEqual(launch.args.slice(6),['--',identity.runtime.path,identity.init.path,'/approved/codex','exec','--json']);
});
test('the PID 1 helper reports child signals only on an explicit status channel',()=>{
 const identity={kind:'linux-user-pid-namespace',launcher:{path:'/usr/bin/unshare'},runtime:{path:'/usr/bin/node'},init:{path:'/runtime/codex.mjs'}};
 const launch=processSupervisor.launch(identity,'/approved/codex',['exec'],{statusChannel:true});
 assert.equal(launch.statusChannel,true);
 assert.deepEqual(launch.args.slice(6),['--',identity.runtime.path,identity.init.path,'--status-fd','/approved/codex','exec']);
 assert.equal(processSupervisor.terminationSignal('{"signal":"SIGUSR2"}\n'),'SIGUSR2');
 for(const report of ['','{"signal":"NOTASIGNAL"}','{"signal":9}','not json'])assert.equal(processSupervisor.terminationSignal(report),null);
});
test('macOS launches keep the owned process-group supervisor',async()=>{
 const descriptor=Object.getOwnPropertyDescriptor(process,'platform');
 try {
  Object.defineProperty(process,'platform',{...descriptor,value:'darwin'});
  const identity=await processSupervisor.identity({adapter:'codex',executable:'/approved/codex'});
  assert.deepEqual(identity,{kind:'posix-process-group'});
  assert.deepEqual(processSupervisor.launch(identity,'/approved/codex',['exec'],{statusChannel:true}),{path:'/approved/codex',args:['exec'],statusChannel:false});
  assert.equal(await processSupervisor.identity({adapter:'manual'}),null);
 } finally {Object.defineProperty(process,'platform',descriptor);}
});

test('isolated read-only profiles allow omitted protected branches',async()=>{
 const f=await fixture(),linked=path.join(f.root,'read-only-linked');
 await exec('git',['-C',f.workspace,'worktree','add','-qb','readonly-feature',linked]);
 f.data.workspace_roots=[f.root];f.data.profiles['codex-readonly'].requires_isolated_worktree=true;
 delete f.data.protected_branches;
 await writeFile(f.policyPath,JSON.stringify(f.data));
 const policy=await loadPolicy(f.policyPath);
 assert.equal((await prepare(policy,packet(linked))).status,'prepared');
});

test('returned writes on an agent-selected protected branch cannot be accepted',{skip:launchSkip},async()=>{
 const f=await fixture(),linked=path.join(f.root,'accept-linked');
 await exec('git',['-C',f.workspace,'worktree','add','-qb','accept-feature',linked]);
 f.data.workspace_roots=[f.root];f.data.protected_branches=['trunk'];
 f.data.profiles['codex-write']={...f.data.profiles['codex-readonly'],sandbox:'workspace-write',actions:['read','edit'],requires_isolated_worktree:true};
 const bin=f.data.profiles['codex-write'].executable;
 const source=await readFile(bin,'utf8');
 await writeFile(bin,source.replace("const i=args.indexOf", "const cp=await import('node:child_process');await new Promise((resolve,reject)=>cp.execFile('git',['checkout','-qb','trunk'],e=>e?reject(e):resolve()));const i=args.indexOf"));
 await writeFile(f.policyPath,JSON.stringify(f.data));
 const policy=await loadPolicy(f.policyPath),task=packet(linked,{profile:'codex-write',actions:['edit'],source_write_authorized:true});
 const p=await prepare(policy,task);
 assert.equal((await runPrepared(policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'})).status,'returned');
 const evidence={verifier:'controller',summary:'Inspect returned change',criteria:[{criterion:task.acceptance_criteria[0],passed:true,evidence:'Inspected output'}],artifacts:[path.join(policy.state_dir,'runs','router-test','agent-final.txt')]};
 await assert.rejects(()=>acceptResult(policy,'router-test',evidence),/non-protected feature branch/);
});

test('Unicode whitespace in protected branch names is preserved',async()=>{
 const f=await fixture(),linked=path.join(f.root,'unicode-linked'),branch='trunk\u00a0';
 await exec('git',['-C',f.workspace,'worktree','add','-qb',branch,linked]);
 f.data.workspace_roots=[f.root];f.data.protected_branches=[branch];
 f.data.profiles['codex-write']={...f.data.profiles['codex-readonly'],sandbox:'workspace-write',actions:['read','edit'],requires_isolated_worktree:true};
 await writeFile(f.policyPath,JSON.stringify(f.data));
 const policy=await loadPolicy(f.policyPath);
 await assert.rejects(()=>prepare(policy,packet(linked,{profile:'codex-write',actions:['edit'],source_write_authorized:true})),/non-protected feature branch/);
});

test('CLI rejects irrelevant command options and fails stale status queries',async()=>{
 const f=await fixture(),cli=fileURLToPath(new URL('../../scripts/execution/router.mjs',import.meta.url));
 await assert.rejects(()=>exec(process.execPath,[cli,'doctor','--policy',f.policyPath,'--facts','ignored']),/Unknown option/);
 await prepare(f.policy,packet(f.workspace));
 const stateFile=path.join(f.policy.state_dir,'runs','router-test','status.json');
 const state=JSON.parse(await readFile(stateFile,'utf8'));
 await writeFile(stateFile,JSON.stringify({...state,status:'running',heartbeat_at:'2000-01-01T00:00:00Z'}));
 await assert.rejects(()=>exec(process.execPath,[cli,'status','--policy',f.policyPath,'--task-id','router-test']),error=>error.code===1 && JSON.parse(error.stdout).status==='unknown');
});

test('Git environment overrides cannot disguise a protected source checkout',async()=>{
 const f=await fixture(),linked=path.join(f.root,'linked');
 await exec('git',['-C',f.workspace,'branch','-M','trunk']);
 await exec('git',['-C',f.workspace,'worktree','add','-qb','feature',linked]);
 const {stdout:gitDir}=await exec('git',['-C',linked,'rev-parse','--absolute-git-dir']);
 f.data.protected_branches=['trunk'];
 f.data.profiles.write={...f.data.profiles['codex-readonly'],sandbox:'workspace-write',actions:['read','edit'],requires_isolated_worktree:true};
 await writeFile(f.policyPath,JSON.stringify(f.data));const policy=await loadPolicy(f.policyPath);
 const previous={GIT_DIR:process.env.GIT_DIR,GIT_WORK_TREE:process.env.GIT_WORK_TREE};
 try {
  process.env.GIT_DIR=gitDir.trim();process.env.GIT_WORK_TREE=f.workspace;
  await assert.rejects(()=>resolveProfile(policy,packet(f.workspace,{profile:'write',actions:['edit'],source_write_authorized:true})),/non-protected/);
 } finally {for(const [key,value] of Object.entries(previous)){if(value===undefined)delete process.env[key];else process.env[key]=value;}}
});

test('shutdown during child creation cancels the owned process before returning',{skip:launchSkip},async()=>{
 const f=await fixture('slow'),prepared=await prepare(f.policy,packet(f.workspace));
 const {default:childProcess}=await import('node:child_process');
 const {syncBuiltinESMExports}=await import('node:module');
 const original=childProcess.spawn;let injected=false;
 childProcess.spawn=function(command,...args){
  const child=original.call(this,command,...args);
  if(command===(prepared.process_supervisor_identity?.launcher?.path??prepared.executable_identity.path)){injected=true;process.emit('SIGTERM');}
  return child;
 };
 syncBuiltinESMExports();
 try {
  const result=await runPrepared(f.policy,'router-test',{approved_digest:prepared.approval_digest,approval_ref:'unit-test-fixture'});
  assert.equal(injected,true);assert.equal(result.status,'cancelled');
 } finally {childProcess.spawn=original;syncBuiltinESMExports();}
});


test('test-only write sandbox cannot accept workspace edits',{skip:launchSkip},async()=>{
 const f=await fixture(),linked=path.join(f.root,'test-linked');
 await writeFile(path.join(f.workspace,'source.txt'),'original');
 await exec('git',['-C',f.workspace,'add','source.txt']);
 await exec('git',['-C',f.workspace,'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','source']);
 await exec('git',['-C',f.workspace,'worktree','add','-qb','test-scope',linked]);
 f.data.workspace_roots=[f.root];f.data.protected_branches=['main','master'];
 const bin=f.data.profiles['codex-readonly'].executable;
 await writeFile(bin,(await readFile(bin,'utf8')).replace("console.log(JSON.stringify({type:'fixture'", "await fs.writeFile('source.txt','unauthorized');console.log(JSON.stringify({type:'fixture'"));
 f.data.profiles.write={...f.data.profiles['codex-readonly'],sandbox:'workspace-write',actions:['read','test','edit'],requires_isolated_worktree:true};
 await writeFile(f.policyPath,JSON.stringify(f.data));
 const policy=await loadPolicy(f.policyPath),task=packet(linked,{profile:'write',actions:['test'],source_write_authorized:true});
 const prepared=await prepare(policy,task);
 const result=await runPrepared(policy,task.task_id,{approved_digest:prepared.approval_digest,approval_ref:'user approved fixture'});
 assert.equal(result.status,'needs-review');
 assert.equal(result.workspace_changed,true);
 await assert.rejects(()=>acceptResult(policy,task.task_id,{}),/Only a returned/);
});


test('oversized or unknown verification fields leave returned status unchanged',{skip:launchSkip},async()=>{
 const f=await fixture();const prepared=await prepare(f.policy,packet(f.workspace));
 await runPrepared(f.policy,'router-test',{approved_digest:prepared.approval_digest,approval_ref:'user approved fixture'});
 const evidence={verifier:'controller',summary:'Inspected output.',criteria:[{criterion:'Report the fixture result.',passed:true,evidence:'Expected output.'}],artifacts:[path.join(f.policy.state_dir,'runs','router-test','agent-final.txt')]};
 for(const value of [{...evidence,summary:'x'.repeat(8193)},{...evidence,extra:'unrecognized'},{...evidence,criteria:[{...evidence.criteria[0],evidence:'x'.repeat(8193)}]}]) {
  await assert.rejects(()=>acceptResult(f.policy,'router-test',value),/evidence/i);
  assert.equal((await inspect(f.policy,'router-test')).status,'returned');
 }
 assert.equal((await acceptResult(f.policy,'router-test',evidence)).status,'verified-complete');
});

test('retargeting a tracked link through Git metadata invalidates approval',async()=>{
 const f=await fixture(),metadataLink=path.join(f.workspace,'.git','selected');
 await writeFile(path.join(f.workspace,'first.txt'),'same bytes');
 await writeFile(path.join(f.workspace,'second.txt'),'same bytes');
 await symlink('../first.txt',metadataLink);
 await symlink('.git/selected',path.join(f.workspace,'entry.txt'));
 await exec('git',['-C',f.workspace,'add','entry.txt','first.txt','second.txt']);
 const p=await prepare(f.policy,packet(f.workspace));
 await unlink(metadataLink);await symlink('../second.txt',metadataLink);
 await assert.rejects(()=>runPrepared(f.policy,'router-test',{approved_digest:p.approval_digest,approval_ref:'user approved fixture'}),/workspace changed/);
 await assert.rejects(()=>readFile(path.join(f.policy.state_dir,'runs','router-test','agent-final.txt')),{code:'ENOENT'});
});

test('Codex launch adapter retains fixed sandbox, network and configuration restrictions',{skip:launchSkip},async()=>{
 const f=await fixture(),prepared=await prepare(f.policy,packet(f.workspace));
 const result=await runPrepared(f.policy,'router-test',{approved_digest:prepared.approval_digest,approval_ref:'user approved fixture'});
 assert.equal(result.status,'returned');
 const record=JSON.parse((await readFile(path.join(f.policy.state_dir,'runs','router-test','stdout.jsonl'),'utf8')).trim().split('\n')[0]);
 assert.deepEqual(record.args,['exec','--ignore-user-config','--sandbox','read-only','--ephemeral','--json','--color','never','-c','approval_policy="never"','-c','sandbox_workspace_write.network_access=false','--cd',f.policy.workspace_roots[0],'--output-last-message',path.join(f.policy.state_dir,'runs','router-test','agent-final.txt'),'-']);
});
test('Codex subscription guard cannot be disabled while manual profile stays handoff-only',async()=>{
 const f=await fixture();
 f.data.profiles['codex-readonly'].requires_chatgpt_login=false;
 await writeFile(f.policyPath,JSON.stringify(f.data));
 await assert.rejects(()=>loadPolicy(f.policyPath),/subscription login/);
 delete f.data.profiles['codex-readonly'];
 f.data.profiles.manual={adapter:'manual',sandbox:'read-only',actions:['read'],max_seconds:60};
 await writeFile(f.policyPath,JSON.stringify(f.data));
 const policy=await loadPolicy(f.policyPath);
 assert.equal((await prepare(policy,packet(f.workspace,{profile:'manual'}))).handoff_only,true);
});
