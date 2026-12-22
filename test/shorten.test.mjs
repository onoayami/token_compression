import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

test('passing-test output is shortened without touching anything else (Python unit tests)', () => {
  const python = process.platform === 'win32' ? 'python' : 'python3';
  const result = spawnSync(python, ['-B', fileURLToPath(new URL('./shorten_test.py', import.meta.url))], { encoding: 'utf8', env: { ...process.env, PYTHONUTF8: '1' } });
  assert.equal(result.status, 0, result.stderr || String(result.error));
  assert.match(result.stderr, /Ran [1-9]\d* tests/);
});
