import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const source = readFileSync(new URL('../../scripts/pr/lifecycle.workflow', import.meta.url), 'utf8');
const execute = runInNewContext(`(async (args, agent, parallel, phase) => {
${source.replace('export const meta =', 'const meta =')}
})`);

function scenario() {
  const head = 'a'.repeat(40);
  const base = 'b'.repeat(40);
  const files = ['src/a.py', 'tests/test_a.py'];
  const threadIds = ['thread-first', 'thread-second'];
  return {
    repair: {
      state: 'ready', head, base, thread_id: 'repair', files,
      unresolved_thread_ids: threadIds,
      verification: { run_id: 42, run_attempt: 1 }, provider_retry: null, summary: 'Verified fixture CI.',
    },
    reviews: ['correctness', 'security'].map(kind => ({
      kind, reviewer_thread_id: kind, head, base, complete: true,
      reviewed_files: files, findings: [],
      resolutions: threadIds.map(thread_id => ({ thread_id, reason: `${kind} verified the fixture discussion.` })),
      summary: 'Reviewed fixture diff.',
    })),
    integration: { state: 'merged', number: 7, head, summary: 'Fixture integration result.' },
  };
}

async function run(input, responses = [input.repair, ...input.reviews, input.integration]) {
  let calls = 0;
  let publisherCalled = false;
  let publisherPrompt;
  const result = await execute(
    { repository: 'example/project', author: 'trusted', number: 7, controller: '/trusted/lifecycle.py' },
    async prompt => {
      const response = responses[calls++];
      if (response === input.integration) {
        publisherCalled = true;
        publisherPrompt = prompt;
      }
      return typeof response === 'function' ? response(prompt) : response;
    },
    async jobs => Promise.all(jobs.map(job => job())),
    () => {},
  );
  return { result, publisherCalled, publisherPrompt };
}

for (const [index, kind] of ['correctness', 'security'].entries()) {
  for (const revision of ['head', 'base']) {
    test(`blocks a ${kind} review of a different ${revision} before publication`, async () => {
      const input = scenario();
      input.reviews[index][revision] = 'c'.repeat(40);
      const { result, publisherCalled } = await run(input);
      assert.equal(result.state, 'blocked');
      assert.equal(publisherCalled, false);
    });
  }
}

for (const [name, mutate] of [
  ['failed review', input => { input.reviews[0] = null; }],
  ['incomplete review', input => { input.reviews[0].complete = false; }],
  ['duplicate reviewer', input => { input.reviews[1].reviewer_thread_id = input.reviews[0].reviewer_thread_id; }],
  ['repair-owned review', input => { input.reviews[0].reviewer_thread_id = input.repair.thread_id; }],
  ['missing file coverage', input => { input.reviews[0].reviewed_files = ['src/a.py']; }],
  ['extraneous file coverage', input => { input.reviews[0].reviewed_files = [...input.repair.files, 'unexpected.py']; }],
  ['duplicate file coverage', input => { input.reviews[0].reviewed_files = [...input.repair.files, 'src/a.py']; }],
  ['missing discussion disposition', input => { input.reviews[0].resolutions.pop(); }],
  ['jointly partial discussion dispositions', input => { for (const review of input.reviews) review.resolutions.pop(); }],
  ['omitted discussion dispositions', input => { for (const review of input.reviews) review.resolutions = []; }],
  ['duplicate discussion disposition', input => { input.reviews[0].resolutions[1] = input.reviews[0].resolutions[0]; }],
  ['unexpected discussion disposition', input => { input.reviews[0].resolutions[1].thread_id = 'unexpected-thread'; }],
  ['duplicate discussion snapshot', input => { input.repair.unresolved_thread_ids.push('thread-first'); }],
]) {
  test(`blocks ${name} before publication`, async () => {
    const input = scenario();
    mutate(input);
    const { result, publisherCalled } = await run(input);
    assert.equal(result.state, 'blocked');
    assert.equal(publisherCalled, false);
  });
}

for (const invalid of ['missing', 'different PR', 'different head']) {
  test(`does not report integration success for a ${invalid} result`, async () => {
    const input = scenario();
    if (invalid === 'missing') input.integration = null;
    if (invalid === 'different PR') input.integration.number = 8;
    if (invalid === 'different head') input.integration.head = 'c'.repeat(40);
    const { result } = await run(input);
    assert.equal(result.state, 'blocked');
    assert.equal(result.number, 7);
    assert.equal(result.head, input.repair.head);
  });
}

for (const state of ['merged', 'waiting', 'blocked']) {
  test(`preserves an exact-head ${state} integration result`, async () => {
    const input = scenario();
    input.integration.state = state;
    const { result, publisherCalled } = await run(input);
    assert.equal(publisherCalled, true);
    assert.equal(result.state, state);
    assert.equal(result.number, 7);
    assert.equal(result.head, input.repair.head);
  });
}

for (const state of ['closed', 'waiting', 'blocked']) {
  test(`preserves a terminal ${state} repair result without publication`, async () => {
    const input = scenario();
    input.repair.state = state;
    input.repair.verification = {};
    const { result, publisherCalled } = await run(input);
    assert.equal(result.state, state);
    assert.equal(result.number, 7);
    assert.equal(result.head, input.repair.head);
    assert.equal(publisherCalled, false);
  });
}

for (const [state, outcome, expected] of [
  ['ready', 'accepted', 'waiting'],
  ['ready', 'completed', 'waiting'],
  ['waiting', 'accepted', 'waiting'],
  ['ready', 'refused', 'blocked'],
  ['ready', 'uncertain', 'blocked'],
  ['closed', 'completed', 'closed'],
]) {
  test(`ends the workflow after a ${outcome} provider retry reported as ${state}`, async () => {
    const input = scenario();
    input.repair.state = state;
    input.repair.provider_retry = {
      provider: 'external', operation: 'webhook_redelivery', target_id: '9007199254740993',
      head: input.repair.head, outcome,
    };
    const { result, publisherCalled } = await run(input, [
      input.repair, () => assert.fail('No review or later repair may follow a provider retry'),
    ]);
    assert.equal(result.state, expected);
    assert.equal(result.head, input.repair.head);
    assert.deepEqual(result.provider_retry, input.repair.provider_retry);
    assert.equal(publisherCalled, false);
  });
}

test('blocks a provider retry record for a different revision', async () => {
  const input = scenario();
  input.repair.provider_retry = {
    provider: 'external', operation: 'job_rerun', target_id: '42',
    head: 'c'.repeat(40), outcome: 'accepted',
  };
  const { result } = await run(input, [
    input.repair, () => assert.fail('A mismatched retry record must not advance'),
  ]);
  assert.equal(result.state, 'blocked');
});

test('blocks a malformed retry revision even when both revision fields agree', async () => {
  const input = scenario();
  input.repair.head = 'not-a-revision';
  input.repair.provider_retry = {
    provider: 'external', operation: 'job_rerun', target_id: '42',
    head: input.repair.head, outcome: 'accepted',
  };
  const { result } = await run(input, [
    input.repair, () => assert.fail('A malformed retry revision must not advance'),
  ]);
  assert.equal(result.state, 'blocked');
});

test('a retry in the second repair round stops before further review or publication', async () => {
  const first = scenario();
  first.reviews[0].findings = [
    { severity: 'medium', file: 'src/a.py', detail: 'Provider evidence is stale.', fix: 'Diagnose the stale provider result.' },
  ];
  const second = scenario();
  second.repair.provider_retry = {
    provider: 'external', operation: 'workflow_rerun', target_id: '43',
    head: second.repair.head, outcome: 'completed',
  };
  const { result, publisherCalled } = await run(second, [
    first.repair, ...first.reviews, second.repair,
    () => assert.fail('The second-round retry must also end the workflow'),
  ]);
  assert.equal(result.state, 'waiting');
  assert.equal(publisherCalled, false);
});

test('publishes only after both reviewers account for every unresolved discussion', async () => {
  const input = scenario();
  input.reviews[1].resolutions.reverse();
  const { result, publisherCalled, publisherPrompt } = await run(input);
  const resolutions = JSON.parse(publisherPrompt.split('\n').find(line => line.startsWith('[')));
  assert.equal(result.state, 'merged');
  assert.equal(publisherCalled, true);
  assert.deepEqual(resolutions, input.reviews[0].resolutions);
});

test('allows integration when there are no unresolved discussions', async () => {
  const input = scenario();
  input.repair.unresolved_thread_ids = [];
  for (const review of input.reviews) review.resolutions = [];
  const { result, publisherCalled } = await run(input);
  assert.equal(result.state, 'merged');
  assert.equal(publisherCalled, true);
});

test('repairs an independent finding and integrates only the newly reviewed revision', async () => {
  const first = scenario();
  const second = scenario();
  const finding = {
    severity: 'high', file: 'src/a.py',
    detail: 'Missing signatures are accepted before publication.',
    fix: 'Reject a missing signature before updating the branch.',
  };
  first.reviews[0].findings = [finding];
  for (const review of first.reviews) review.resolutions = [];
  second.repair.head = 'c'.repeat(40);
  second.repair.thread_id = 'repair-next';
  second.repair.verification.run_id = 43;
  for (const review of second.reviews) review.head = second.repair.head;
  second.integration.head = second.repair.head;
  const repairFromFeedback = prompt => prompt.includes(finding.detail) && prompt.includes(finding.fix)
    ? second.repair
    : { ...second.repair, state: 'blocked', summary: 'Missing actionable review feedback.' };
  const { result, publisherCalled } = await run(second, [
    first.repair, ...first.reviews, repairFromFeedback, ...second.reviews, second.integration,
  ]);
  assert.equal(result.state, 'merged');
  assert.equal(result.head, second.repair.head);
  assert.equal(publisherCalled, true);
});

test('stops without publication when both independent review rounds retain findings', async () => {
  const first = scenario();
  const second = scenario();
  const finding = { severity: 'high', file: 'src/a.py', detail: 'An unsigned publication is accepted.', fix: 'Require a signature.' };
  first.reviews[0].findings = [finding];
  second.reviews[0].findings = [finding];
  const { result, publisherCalled } = await run(second, [
    first.repair, ...first.reviews, second.repair, ...second.reviews, second.integration,
  ]);
  assert.equal(result.state, 'blocked');
  assert.equal(result.findings[0].detail, finding.detail);
  assert.equal(publisherCalled, false);
});
