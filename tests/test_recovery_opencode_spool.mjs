import assert from 'node:assert/strict';
import { chmodSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createRecoveryPlugin } from '../.opencode/plugins/lemely-recovery/recovery.js';
import { buildEvent, createSpoolHandler, excerpt, writeEvent } from '../.opencode/plugins/lemely-recovery/spool.js';

const NOW = Date.parse('2026-12-21T03:14:07Z');
const base = {
  v: 1,
  agent: 'opencode',
  root_session_id: null,
  cwd: '/work/repo',
  ts: '2026-12-21T03:14:07Z',
  hook_version: 'p1.3-1',
};

// session.error maps to the contract event, with name and message only.
const errored = new Set();
assert.deepEqual(
  buildEvent(
    {
      type: 'session.error',
      properties: {
        sessionID: 'ses_1',
        error: { name: 'APIError', data: { message: 'rate_limit_error: quota reached', responseBody: 'SECRET BODY' } },
      },
    },
    { cwd: '/work/repo', errored, now: NOW },
  ),
  { ...base, session_id: 'ses_1', kind: 'opencode.session_error', error_text_excerpt: 'APIError: rate_limit_error: quota reached' },
);

// Idle after an error is marked once; idle without an error is not an event.
assert.deepEqual(buildEvent({ type: 'session.idle', properties: { sessionID: 'ses_1' } }, { cwd: '/work/repo', errored, now: NOW }), {
  ...base,
  session_id: 'ses_1',
  kind: 'opencode.idle_after_error',
  error_text_excerpt: null,
});
assert.equal(buildEvent({ type: 'session.idle', properties: { sessionID: 'ses_1' } }, { errored, now: NOW }), null);
assert.equal(buildEvent({ type: 'session.idle', properties: { sessionID: 'ses_2' } }, { errored, now: NOW }), null);

// Other events, junk and a missing session id are ignored.
for (const event of [undefined, null, {}, { type: 'message.updated', properties: { sessionID: 's' } }, { type: 'session.error', properties: {} }]) {
  assert.equal(buildEvent(event, { errored: new Set(), now: NOW }), null);
}

// Redaction mirrors the Python writer.
for (const secret of [
  'sk-ant-api03-abcdefghijklmnop',
  'ghp_abcdefghijklmnopqrstuvwxyz0123456789',
  'AKIAABCDEFGHIJKLMNOP',
  'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abcdefghijk',
  '0123456789abcdef0123456789abcdef01234567',
  'student@example.com',
]) {
  const out = excerpt(`failed near ${secret} retry`);
  assert.ok(!out.includes(secret), secret);
  assert.ok(out.includes('[redacted]'), secret);
}
assert.ok(!excerpt('api_key=hunter2hunter2').includes('hunter2'));
assert.ok(!excerpt('open /home/alice/x').includes('alice'));
assert.equal(excerpt('rate_limit_error: quota reached. Resets in 2h10m'), 'rate_limit_error: quota reached. Resets in 2h10m');
assert.ok(excerpt('word \n '.repeat(400)).length <= 512);
assert.equal(excerpt(''), null);
assert.equal(excerpt(7), null);

// Atomic write: modes, name, exact JSON, no tmp left behind.
const dir = join(mkdtempSync(join(tmpdir(), 'spool-')), 'spool');
const event = { ...base, session_id: 'ses_1', kind: 'opencode.session_error', error_text_excerpt: null };
const path = writeEvent(event, { directory: dir, now: NOW, rand: 'deadbeef' });
assert.equal(path, join(dir, `${NOW}-opencode-deadbeef.json`));
assert.deepEqual(JSON.parse(readFileSync(path, 'utf8')), event);
assert.equal(statSync(path).mode & 0o777, 0o600);
assert.equal(statSync(dir).mode & 0o777, 0o700);
assert.deepEqual(readdirSync(dir), [`${NOW}-opencode-deadbeef.json`]);

// A read-only spool dir fails open: null, no throw.
if (process.getuid?.() !== 0) {
  const ro = join(mkdtempSync(join(tmpdir(), 'spool-ro-')), 'spool');
  mkdirSync(ro, { mode: 0o500 });
  chmodSync(ro, 0o500);
  assert.equal(writeEvent(event, { directory: ro, now: NOW }), null);
  const handler = createSpoolHandler({ cwd: '/work/repo', directory: ro });
  await handler({ event: { type: 'session.error', properties: { sessionID: 's', error: { name: 'UnknownError' } } } });
  chmodSync(ro, 0o700);
}

// The plugin exposes the handler as its `event` hook and still registers its context hooks.
process.env.LEMELY_SPOOL_DIR = join(mkdtempSync(join(tmpdir(), 'spool-plugin-')), 'spool');
const plugin = createRecoveryPlugin({ root: '/work/repo', command: ['node', '-e', ''] });
assert.equal(plugin.id, 'lemely-recovery');
assert.equal(typeof plugin.event, 'function');
await plugin.event({ event: { type: 'session.error', properties: { sessionID: 'ses_p', error: { name: 'UnknownError', data: { message: 'boom' } } } } });
await plugin.event({ event: { type: 'session.idle', properties: { sessionID: 'ses_p' } } });
const written = readdirSync(process.env.LEMELY_SPOOL_DIR).sort().map((f) => JSON.parse(readFileSync(join(process.env.LEMELY_SPOOL_DIR, f), 'utf8')));
assert.deepEqual(
  written.map((e) => [e.kind, e.session_id, e.cwd]).sort(),
  [
    ['opencode.idle_after_error', 'ses_p', '/work/repo'],
    ['opencode.session_error', 'ses_p', '/work/repo'],
  ],
);
await plugin.event(undefined); // junk never throws
