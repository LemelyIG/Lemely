import assert from 'node:assert/strict';
import { chmodSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, statSync, symlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createRecoveryPlugin } from '../.opencode/plugins/lemely-recovery/recovery.js';
import { buildEvent, createSpoolHandler, excerpt, startSpool, validCwd, writeEvent } from '../.opencode/plugins/lemely-recovery/spool.js';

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

// Unsafe session ids and cwds are dropped (spool is a hint, but never a source of argv or paths).
for (const bad of ['--foo', '-x', 'a b', 'a;b', 'a/b', '', 'x'.repeat(129), '$(id)', 7, undefined]) {
  assert.equal(buildEvent({ type: 'session.error', data: { sessionID: bad } }, { cwd: '/work/repo', errored: new Set(), now: NOW }), null, String(bad));
}
for (const bad of ['relative', '.', '/a/../b', '/a//b', '/a\0b', '/' + 'd/'.repeat(3000), 7, '', undefined]) {
  assert.equal(validCwd(bad), false, String(bad));
  assert.equal(buildEvent({ type: 'session.error', data: { sessionID: 's1' } }, { cwd: bad, errored: new Set(), now: NOW }), null, String(bad));
}
assert.equal(validCwd('/work/repo'), true);

// A symlinked spool dir is refused.
const target = mkdtempSync(join(tmpdir(), 'spool-target-'));
const link = join(mkdtempSync(join(tmpdir(), 'spool-link-')), 'spool');
symlinkSync(target, link);
assert.equal(writeEvent(event, { directory: link, now: NOW }), null);
assert.deepEqual(readdirSync(target), []);

// OpenCode 2 shape: {type, data, location}; the event's own directory wins over the setup one.
const v2 = buildEvent(
  { type: 'session.error', data: { sessionID: 'ses_v2', error: { name: 'APIError', message: 'overloaded' } }, location: { directory: '/work/wt-b' } },
  { cwd: '/work/main', errored: new Set(), now: NOW },
);
assert.equal(v2.cwd, '/work/wt-b');
assert.equal(v2.error_text_excerpt, 'APIError: overloaded');

// Load the plugin the way OpenCode 2 does: default export { id, setup(ctx) }, events arrive
// through ctx.event.subscribe, scoped to the setup location. No top-level `event` hook.
const plugin = createRecoveryPlugin({ root: '/work/repo', command: ['node', '-e', ''] });
assert.equal(plugin.id, 'lemely-recovery');
assert.equal(plugin.event, undefined);
const spoolRoot = mkdtempSync(join(tmpdir(), 'spool-plugin-'));
process.env.LEMELY_SPOOL_DIR = join(spoolRoot, 'spool');
const location = { directory: '/work/wt-a', workspaceID: 'w1' };
const bus = [
  { type: 'session.created', data: { sessionID: 'ses_p' }, location },
  { type: 'session.error', data: { sessionID: 'ses_p', error: { name: 'UnknownError', data: { message: 'boom' } } }, location },
  { type: 'session.error', data: { sessionID: 'ses_other' }, location: { directory: '/work/elsewhere', workspaceID: 'w2' } },
  { type: 'session.idle', data: { sessionID: 'ses_p' }, location },
  { type: 'session.idle', data: { sessionID: 'ses_p' }, location },
];
const hooks = {};
let subscribed = false;
const ctx = {
  location,
  session: { hook: async (name, handler) => { hooks[name] = handler; } },
  tool: { hook: async () => {} },
  event: {
    subscribe(options) {
      subscribed = true;
      assert.ok(options.signal instanceof AbortSignal);
      return (async function* () { yield* bus; })();
    },
  },
};
await plugin.setup(ctx);
await new Promise((resolve) => setTimeout(resolve, 100));
assert.ok(subscribed);
assert.deepEqual(Object.keys(hooks).sort(), ['compaction', 'context']);
const written = readdirSync(process.env.LEMELY_SPOOL_DIR).sort().map((f) => JSON.parse(readFileSync(join(process.env.LEMELY_SPOOL_DIR, f), 'utf8')));
assert.deepEqual(
  written.map((e) => [e.kind, e.session_id, e.cwd, e.error_text_excerpt]).sort(),
  [
    ['opencode.idle_after_error', 'ses_p', '/work/wt-a', null],
    ['opencode.session_error', 'ses_p', '/work/wt-a', 'UnknownError: boom'],
  ],
);

// A host without ctx.event, or a throwing subscription, still sets up cleanly.
assert.equal(startSpool({}), null);
await createRecoveryPlugin({ root: '/work/repo', command: ['node', '-e', ''] }).setup({ event: { subscribe() { throw new Error('x'); } } });
