import assert from 'node:assert/strict';
import test from 'node:test';
import { localDaguUrl, portSchema } from './connection.mjs';

test('only integer TCP ports can become a loopback Dagu URL', () => {
  for (const port of [1, 8085, 65535]) {
    assert.equal(localDaguUrl(port), `http://127.0.0.1:${port}/`);
    assert.deepEqual(portSchema['~standard'].validate(port), { value: port });
  }
});

test('invalid ports cannot become navigation targets or saved settings', () => {
  for (const value of [0, -1, 65536, 1.5, NaN, Infinity, '8085', 'https://example.com', null, undefined]) {
    assert.throws(() => localDaguUrl(value), /integer TCP port/);
    assert.ok(portSchema['~standard'].validate(value).issues);
  }
});
