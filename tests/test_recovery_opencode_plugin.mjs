import assert from 'node:assert/strict';
import { DEFAULT_COMMAND, createRecoveryPlugin, sessionId } from '../.opencode/plugins/lemely-recovery/recovery.js';

// The CLI must be told which harness is calling, or a Claude or agy shell's id could win.
assert.deepEqual(DEFAULT_COMMAND.slice(-4), ['--agent', 'opencode', 'context', '--active']);

assert.equal(sessionId({ sessionID: 'ses_a' }), 'ses_a');
assert.equal(sessionId({ session: { id: 'ses_b' } }), 'ses_b');
assert.equal(sessionId({}, { session: { id: 'ses_c' } }), 'ses_c');
assert.equal(sessionId({}, {}), undefined);

// Echo the id the plugin hands to the child process.
const command = ['node', '-e', 'process.stdout.write(process.env.OPENCODE_SESSION_ID ?? "none")'];
const plugin = createRecoveryPlugin({ root: process.cwd(), command });
const handlers = {};
await plugin.setup({ session: { hook: async (name, handler) => { handlers[name] = handler; } } });
for (const name of ['context', 'compaction']) {
  const event = { sessionID: 'ses_forwarded', system: [] };
  await handlers[name](event);
  assert.deepEqual(event.system, [{ type: 'text', text: 'ses_forwarded' }]);
}
