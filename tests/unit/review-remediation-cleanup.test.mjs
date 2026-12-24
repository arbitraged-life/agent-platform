import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, writeFile, readFile, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { randomUUID } from 'node:crypto';
import { runBox, runWithInferenceProxy, createQuotaWorkspace,
  removeQuotaWorkspace } from '../../runtime/review-remediation/sandbox.mjs';

async function withDocker(script, check) {
  const root=await mkdtemp(join(tmpdir(),'review-cleanup-'));
  const originalPath=process.env.PATH;
  try {
    await writeFile(join(root,'docker'),`#!${process.execPath}
${script}`,{mode:0o755});
    process.env.PATH=`${root}:${originalPath}`;
    await check(root);
  } finally {
    process.env.PATH=originalPath;
    await rm(root,{recursive:true,force:true});
  }
}

function quotaRoot(controllerDir) {
  const id=randomUUID();
  return {type:'quota-volume',name:`review-workspace-${id}`,holder:`review-workspace-holder-${id}`,controllerDir};
}

test('a timed out client with unconfirmed container removal rejects',async()=>{
  await withDocker(`
    if(process.argv[2]==='run')setTimeout(()=>{},10000);
    else process.exit(1);
  `,async root=>{
    await assert.rejects(()=>runBox('image',quotaRoot(root),['agent'],{timeoutMs:100}),/cleanup/i);
  });
});

test('an already absent container accepts cleanup after a failed remove',async()=>{
  await withDocker(`
    const args=process.argv.slice(2);
    if(args[0]==='rm')process.exit(1);
    process.exit(0);
  `,async root=>{
    assert.equal((await runBox('image',quotaRoot(root),['agent'])).code,0);
  });
});

test('quota workspace setup retains its mount and cleanup removes its volume',async()=>{
  await withDocker(`
    const fs=require('node:fs');
    const path=require('node:path');
    const args=process.argv.slice(2);
    fs.appendFileSync(path.join(__dirname,'commands'),JSON.stringify(args)+String.fromCharCode(10));
    if(args[0]==='volume' && args[1]==='create')console.log(args.at(-1));
    if(args[0]==='inspect')console.log('true');
    process.exit(0);
  `,async root=>{
    const workspace=await createQuotaWorkspace('image',root);
    await removeQuotaWorkspace(workspace);
    const commands=(await readFile(join(root,'commands'),'utf8')).trim().split('\n').map(JSON.parse);
    const create=commands.find(args=>args[0]==='volume' && args[1]==='create');
    assert.ok(create.some(arg=>arg.includes('size=536870912')));
    assert.ok(create.some(arg=>arg.includes('nr_inodes=100000')));
    assert.ok(commands.some(args=>args[0]==='run' && args.some(arg=>arg.includes(workspace.name))));
    assert.ok(commands.some(args=>args[0]==='rm' && args.includes(workspace.holder)));
    assert.ok(commands.some(args=>args[0]==='volume' && args[1]==='rm' && args.includes(workspace.name)));
  });
});

test('a failed volume create still removes a volume the daemon may have created',async()=>{
  await withDocker(`
    const fs=require('node:fs');
    const path=require('node:path');
    const args=process.argv.slice(2);
    fs.appendFileSync(path.join(__dirname,'commands'),JSON.stringify(args)+String.fromCharCode(10));
    if(args[0]==='volume' && args[1]==='create')process.exit(1);
    process.exit(0);
  `,async root=>{
    await assert.rejects(()=>createQuotaWorkspace('image',root),/workspace volume is unavailable/);
    const commands=(await readFile(join(root,'commands'),'utf8')).trim().split('\n').map(JSON.parse);
    const name=commands.find(args=>args[0]==='volume' && args[1]==='create').at(-1);
    assert.ok(commands.some(args=>args[0]==='volume' && args[1]==='rm' && args.includes(name)));
    assert.ok(!commands.some(args=>args[0]==='run'));
  });
});

test('proxy removal failure still attempts network cleanup and rejects success',async()=>{
  const log=[];
  await withDocker(`
    const fs=require('node:fs/promises');
    (async()=>{
    const path=require('node:path');
    const args=process.argv.slice(2);
    await fs.appendFile(path.join(__dirname,'commands'),JSON.stringify(args)+String.fromCharCode(10));
    if(args.includes('ls'))process.exit(1);
    if(args[0]==='rm' && args.at(-1).startsWith('review-proxy-'))process.exit(1);
    process.exit(0);
    })();
  `,async root=>{
    await assert.rejects(()=>runWithInferenceProxy('image',quotaRoot(root),['agent'],{
      proxyEnvironment:{},controllerDir:root,
    }),/cleanup/i);
    log.push(...(await readFile(join(root,'commands'),'utf8')).trim().split('\n').map(JSON.parse));
    assert.ok(log.some(args=>args[0]==='network' && args[1]==='rm'));
  });
});
