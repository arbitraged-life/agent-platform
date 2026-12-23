import { eligiblePR, selectThreads, fingerprint, attemptDecision, canResolve, validateChanges } from './policy.mjs';
import { seal, unseal } from './github.mjs';

async function context(api, policy, number) {
  if(!Array.isArray(api.signingKeys) || !api.signingKeys.length || api.signingKeys.length>4 ||
      api.signingKeys.some(key=>typeof key!=='string' || key.length<32))
    throw new Error('A stable ledger signing keyring is required');
  const pr = await api.rest(`/repos/${policy.repository}/pulls/${number}`);
  if (!eligiblePR(pr, policy)) throw new Error('PR is not eligible');
  const identity = await api.rest('/user');
  const comments = await api.all(`/repos/${policy.repository}/issues/${number}/comments`);
  const ledger = comments.flatMap(comment => {
    const record = unseal(comment.body, api.signingKeys);
    if(comment.user.id===identity.id && comment.body.includes('<!-- review-remediation:') && !record?.verified)
      throw new Error('Controller receipt cannot be verified; reconcile historical signing keys');
    return comment.user.id === identity.id && record?.verified && record.data.version === 1 &&
      record.data.repository === policy.repository && record.data.pr === number && record.data.type === 'attempt'
      ? [{...record, commentId:comment.id}] : [];
  });
  return {pr, identity, ledger};
}

function visibleThread(thread, identity, token) {
  return {...thread, comments:thread.comments.filter(c => {
    const signed = c.user.id === identity.id && unseal(c.body, token);
    return !(signed?.verified && signed.data.type === 'resolution' && signed.data.threadId === thread.id);
  })};
}

function recordBody(record, token) {
  const body = `Review remediation: **${record.status}**. Attempt ${record.attempt}. ` +
    `Selected ${record.threadCount} review thread(s); verified ${record.proofs?.length ?? 0}. ` +
    'Unverified findings remain open. No automatic merge or deployment.\n\n' + seal(record, token);
  if(Buffer.byteLength(body)>60000)throw new Error('Attempt receipt exceeds comment budget');
  return body;
}

// Only bounded status codes enter signed public receipts; diagnostic output stays local.
function verificationStatuses(report) {
  if(!report || typeof report!=='object' || Array.isArray(report) || ![0,1,2].includes(report.syntax))
    throw new Error('Invalid verification report');
  const statuses=Object.entries(report).filter(([,status])=>[0,1,2].includes(status));
  if(statuses.length>128 || statuses.some(([name])=>!/^[A-Za-z][A-Za-z0-9_.-]{0,63}$/.test(name)))
    throw new Error('Verification status budget exceeded');
  return Object.fromEntries(statuses);
}

async function update(api, repository, id, record) {
  await api.rest(`/repos/${repository}/issues/comments/${id}`, 'PATCH', {body:recordBody(record,api.signingKeys[0])});
}

function verifierFor(thread, policy) {
  return policy.verifiers.find(v => new RegExp(v.path).test(thread.path) && new RegExp(v.body,'i').test(thread.comments[0].body));
}

async function revoke(api, threadId) {
  try {await api.unresolve(threadId);return true;} catch {return false;}
}

function publicationStateMatches(pr, allThreads, expectedPr, expectedThreads, policy) {
  if(!eligiblePR(pr,policy) || pr.head.sha!==expectedPr.head.sha || pr.head.ref!==expectedPr.head.ref)return false;
  const expectedIds=new Set(expectedThreads.map(thread=>thread.id));
  if(expectedIds.size!==expectedThreads.length || new Set(allThreads.map(thread=>thread.id)).size!==allThreads.length)return false;
  const currentThreads=expectedThreads.map(thread=>allThreads.find(candidate=>candidate.id===thread.id));
  if(currentThreads.some(thread=>!thread))return false;
  // Publication may make the repaired diff threads outdated, but every other
  // eligibility and discussion input must still match the authorized snapshot.
  if(selectThreads(currentThreads.map(thread=>({...thread,isOutdated:false})),policy).length!==expectedThreads.length)return false;
  if(fingerprint(pr,currentThreads)!==fingerprint(expectedPr,expectedThreads))return false;
  return selectThreads(allThreads,policy).every(thread=>expectedIds.has(thread.id));
}

export async function remediate({api, policy, executor, number, apply=false}) {
  const {pr,identity,ledger} = await context(api,policy,number);
  if(ledger.some(entry=>entry.data.status==='pending-ci'))return {status:'pending-ci',selected:0};
  if(ledger.some(entry=>entry.data.status==='reconciliation-required'||entry.data.status==='reserved'||
      entry.data.stage==='publish'&&entry.data.status==='failed'))return {status:'reconciliation-required',selected:0};
  const all = (await api.threads(policy.repository,number)).map(t=>visibleThread(t,identity,api.signingKeys));
  const threads = selectThreads(all,policy);
  if (!threads.length) return {status:'no-feedback',selected:0};
  if (threads.length > policy.maxThreads) return {status:'thread-limit',selected:threads.length};
  if (Buffer.byteLength(JSON.stringify(threads)) > 98304) return {status:'feedback-limit',selected:threads.length};
  const key = fingerprint(pr,threads);
  const decision = attemptDecision(ledger.map(r=>r.data),key,policy.maxAttempts);
  if (decision !== 'run') return {status:decision,selected:threads.length};
  if (!apply) return {status:'eligible',selected:threads.length,headSha:pr.head.sha,
    threads:threads.map(t=>({id:t.id,path:t.path,reviewer:t.comments[0].user.login,verifier:verifierFor(t,policy)?.id??null}))};
  const record = {version:1,type:'attempt',repository:policy.repository,pr:number,key,
    headSha:pr.head.sha,attempt:ledger.length+1,status:'reserved',threadCount:threads.length,proofs:[],createdAt:new Date().toISOString()};
  const reservation = await api.rest(`/repos/${policy.repository}/issues/${number}/comments`,'POST',{body:recordBody(record,api.signingKeys[0])});
  let workspace;
  try {
    record.stage='prepare';
    workspace = await executor.prepare(pr);
    record.stage='verify-before';
    const before = verificationStatuses(await executor.verify(workspace));
    record.before=before;
    const actionable = threads.filter(t=>before[verifierFor(t,policy)?.id] === 1);
    const verifierIds=actionable.map(t=>verifierFor(t,policy).id);
    if (!actionable.length || new Set(verifierIds).size!==verifierIds.length) record.status = 'unverified';
    else {
      record.stage='agent';
      const agent = await executor.run(workspace,actionable,pr);
      if (agent.code !== 0) record.status = agent.code === 124 ? 'agent-timeout' : 'agent-failed';
      else {
        record.stage='generate-and-verify';
        const changes = await executor.changes(workspace);
        const after = verificationStatuses(await executor.verify(workspace));
        record.after=after;
        const proofs = actionable.flatMap(t=>{
          const id=verifierFor(t,policy).id;
          return before[id]===1 && after[id]===0 ? [{threadId:t.id,rootCommentId:t.comments[0].id,verifier:id,before:1,after:0}] : [];
        });
        const lostPassingCheck=Object.entries(before).some(([name,status])=>status===0 && after[name]!==0);
        if (proofs.length!==actionable.length || after.syntax !== 0 || lostPassingCheck) record.status='unverified';
        else {
          validateChanges(changes,policy);
          const credentials=[api.token,...api.signingKeys,process.env[policy.providerEnv]].filter(Boolean);
          if(changes.some(c=>credentials.some(secret=>c.content?.includes(secret))))
            throw new Error('Credential material detected in proposed patch');
          const current = await api.rest(`/repos/${policy.repository}/pulls/${number}`);
          const fresh = (await api.threads(policy.repository,number)).map(t=>visibleThread(t,identity,api.signingKeys));
          const matching = selectThreads(fresh,policy);
          if (!eligiblePR(current,policy) || current.head.sha!==pr.head.sha || fingerprint(current,matching)!==key)
            throw new Error('PR or discussion changed during remediation');
          // Budget the largest eventual receipt before creating an irreversible commit.
          recordBody({...record,status:'pending-ci',stage:'publish',publishedSha:'f'.repeat(40),
            proofs:proofs.map(proof=>({...proof,headSha:'f'.repeat(40),threadHash:'f'.repeat(64),resolved:true,resolution:'external'}))},api.signingKeys[0]);
          record.stage='publish';
          const commit = await api.publish(policy.repository,current.head.ref,current.head.sha,changes);
          const published = {...current,head:{...current.head,sha:commit.oid}};
          record.publishedSha=commit.oid;
          const reconciledPR=await api.rest(`/repos/${policy.repository}/pulls/${number}`);
          const reconciledThreads=(await api.threads(policy.repository,number)).map(t=>visibleThread(t,identity,api.signingKeys));
          if(!publicationStateMatches(reconciledPR,reconciledThreads,published,matching,policy)) {
            record.status='reconciliation-required';record.stage='reconcile-publish';
          } else {
            record.status='pending-ci';
            record.proofs=proofs.map(p=>({...p,headSha:commit.oid,
              threadHash:fingerprint(published,[matching.find(t=>t.id===p.threadId)])}));
          }
        }
      }
    }
  } catch (error) {
    record.status='failed';
    // Detailed subprocess/model output is not copied into public comments.
    record.failure='Error';
  } finally {
    try {
      await update(api,policy.repository,reservation.id,record);
    } finally {
      if (workspace) await executor.cleanup(workspace);
    }
  }
  return {status:record.status,stage:record.stage,selected:threads.length,publishedSha:record.publishedSha,verified:record.proofs.length,before:record.before,after:record.after};
}

export async function finalize({api,policy,number}) {
  const {pr,identity,ledger}=await context(api,policy,number);
  let resolved=0;
  let reconciliation=false;
  for (const entry of ledger.filter(r=>r.verified && r.data.status==='pending-ci')) {
    const record=entry.data;
    if(record.publishedSha!==pr.head.sha) {
      record.status='superseded';
      await update(api,policy.repository,entry.commentId,record);
      continue;
    }
    for (const proof of record.proofs) {
      if (proof.resolved) continue;
      const current=await api.rest(`/repos/${policy.repository}/pulls/${number}`);
      const rawThread=(await api.threads(policy.repository,number)).find(t=>t.id===proof.threadId);
      const thread=rawThread && visibleThread(rawThread,identity,api.signingKeys);
      if (!thread) continue;
      const body=`Addressed in ${proof.headSha}. Independent verifier \`${proof.verifier}\` failed before the change and passed afterward; required CI passed for this exact commit.\n\n`+
        seal({type:'resolution',threadId:thread.id,headSha:proof.headSha},api.signingKeys[0]);
      const alreadyReplied=rawThread.comments.some(c=>{
        const receipt=c.user.id===identity.id && unseal(c.body,api.signingKeys);
        return receipt?.verified && receipt.data.type==='resolution' && receipt.data.threadId===thread.id && receipt.data.headSha===proof.headSha;
      });
      // A confirmed resolution may precede a failed ledger PATCH. Recover only
      // from our authenticated receipt with the same head, discussion and checks.
      if(thread.isResolved) {
        if(!alreadyReplied) {
          proof.resolved=true;proof.resolution='external';
          await update(api,policy.repository,entry.commentId,record);
          continue;
        }
        const currentChecks=await api.checks(policy.repository,current.head.sha);
        if(canResolve(current,{...thread,isResolved:false},proof,currentChecks,policy)) {
          proof.resolved=true;resolved++;
          await update(api,policy.repository,entry.commentId,record);
        } else if(!await revoke(api,thread.id)) {
          proof.resolution='reconciliation-required';record.status='reconciliation-required';reconciliation=true;
          await update(api,policy.repository,entry.commentId,record);
          break;
        }
        continue;
      }
      const currentChecks=await api.checks(policy.repository,current.head.sha);
      if(!canResolve(current,thread,proof,currentChecks,policy))continue;
      if(!alreadyReplied)await api.rest(`/repos/${policy.repository}/pulls/${number}/comments/${proof.rootCommentId}/replies`,'POST',{body});
      const last=await api.rest(`/repos/${policy.repository}/pulls/${number}`);
      const lastThread=(await api.threads(policy.repository,number)).map(t=>visibleThread(t,identity,api.signingKeys)).find(t=>t.id===proof.threadId);
      const latestChecks=await api.checks(policy.repository,last.head.sha);
      if (!lastThread || !canResolve(last,lastThread,proof,latestChecks,policy)) continue;
      // A failed or ambiguous mutation still goes through the same reread and
      // rollback, then surfaces its error instead of reporting a quiet pending run.
      let mutationError;
      try {await api.resolve(lastThread.id);} catch(error) {mutationError=error;}
      let resolutionAuthorized=false;
      try {
        const reconciled=await api.rest(`/repos/${policy.repository}/pulls/${number}`);
        const reconciledThread=(await api.threads(policy.repository,number)).map(t=>visibleThread(t,identity,api.signingKeys)).find(t=>t.id===proof.threadId);
        const reconciledChecks=await api.checks(policy.repository,reconciled.head.sha);
        resolutionAuthorized=Boolean(reconciledThread?.isResolved &&
          canResolve(reconciled,{...reconciledThread,isResolved:false},proof,reconciledChecks,policy));
      } catch(error) {mutationError??=error;}
      if(!resolutionAuthorized) {
        if(!await revoke(api,lastThread.id)) {
          proof.resolution='reconciliation-required';record.status='reconciliation-required';reconciliation=true;
          await update(api,policy.repository,entry.commentId,record);
          break;
        }
        if(mutationError)throw mutationError;
        continue;
      }
      proof.resolved=true;resolved++;
      await update(api,policy.repository,entry.commentId,record);
    }
    if(reconciliation)break;
    if (!reconciliation && record.proofs.every(p=>p.resolved)) {record.status='complete';await update(api,policy.repository,entry.commentId,record);}
  }
  return {status:reconciliation?'reconciliation-required':resolved?'resolved':'pending-or-unverified',resolved};
}
