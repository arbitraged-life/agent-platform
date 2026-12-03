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
  return {
    repair: {
      state: 'ready', head, base, thread_id: 'repair', files,
      verification: { run_id: 42, run_attempt: 1 }, summary: 'Verified fixture CI.',
    },
    reviews: ['correctness', 'security'].map(kind => ({
      kind, reviewer_thread_id: kind, head, base, complete: true,
      reviewed_files: files, findings: [], resolutions: [], summary: 'Reviewed fixture diff.',
    })),
    integration: { state: 'merged', number: 7, head, summary: 'Fixture integration result.' },
  };
}

async function run(input) {
  const responses = [input.repair, ...input.reviews, input.integration];
  let calls = 0;
  const result = await execute(
    { repository: 'example/project', author: 'trusted', number: 7, controller: '/trusted/lifecycle.py' },
    async () => responses[calls++],
    async jobs => Promise.all(jobs.map(job => job())),
    () => {},
  );
  return { result, publisherCalled: calls === 4 };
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
