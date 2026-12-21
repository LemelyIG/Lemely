import assert from 'node:assert/strict';
import { createFeedbackPlugin, isRootSession, payloadFor, promptText } from '../.opencode/plugins/lemely-feedback/index.js';

// OpenCode 2.3 hook shape: { sessionID, messageID, prompt: { text, files }, delivery }.
assert.equal(promptText({ sessionID: 's', prompt: { text: 'hi', files: [] }, delivery: 'steer' }), 'hi');
assert.equal(promptText({ prompt: { text: '' } }), undefined);
assert.equal(promptText({ prompt: { text: 'x', synthetic: true } }), undefined);
assert.equal(promptText({ prompt: {} }), undefined);
assert.equal(promptText({ prompt: 'legacy' }), 'legacy');
assert.equal(promptText({ text: 'hi' }), 'hi');
assert.equal(promptText({ parts: [{ type: 'text', text: 'a' }, { type: 'text', text: 'b', synthetic: true }, { type: 'file' }] }), 'a');
assert.equal(promptText({ text: 'x', synthetic: true }), undefined);
assert.equal(promptText({}), undefined);

assert.deepEqual(payloadFor({ sessionID: 'ses_1', prompt: { text: 'go' } }, {}, '/w'), { sessionID: 'ses_1', text: 'go', cwd: '/w', type: 'prompt' });
assert.equal(payloadFor({ sessionID: 'ses_1', text: 'go', parentID: 'ses_0' }, {}, '/w'), undefined);
assert.equal(payloadFor({ text: 'go' }, { session: { parentID: 'p', id: 's' } }, '/w'), undefined);
assert.equal(payloadFor({ text: 'go' }, {}, '/w'), undefined);

const sessions = { ses_root: { id: 'ses_root' }, ses_child: { id: 'ses_child', parentID: 'ses_root' } };
const api = (extra = {}) => ({
  get: async ({ sessionID }) => {
    if (sessionID === 'ses_boom') throw new Error('lookup failed');
    return sessions[sessionID];
  },
  ...extra,
});
assert.equal(await isRootSession({ session: api() }, 'ses_root'), true);
assert.equal(await isRootSession({ session: api() }, 'ses_child'), false);
assert.equal(await isRootSession({ session: api() }, 'ses_missing'), false);
assert.equal(await isRootSession({}, 'ses_root'), false);

const flush = () => new Promise((resolve) => setImmediate(resolve));

const sent = [];
const plugin = createFeedbackPlugin({ root: '/r', cwd: '/w', forward: (root, payload) => sent.push([root, payload]) });
const handlers = {};
await plugin.setup({ session: api({ hook: async (name, handler) => { handlers[name] = handler; } }) });
// The hook returns synchronously (never awaits the lookup) and returns nothing.
assert.equal(handlers.prompt({ sessionID: 'ses_root', prompt: { text: 'typed', files: [] }, delivery: 'steer' }), undefined);
handlers.prompt({ sessionID: 'ses_child', prompt: { text: 'You are a subagent spawned by another session.\nReply ok' } });
handlers.prompt({ sessionID: 'ses_boom', prompt: { text: 'lookup fails' } });
handlers.prompt({ sessionID: 'ses_root', prompt: { text: 'synthetic', synthetic: true } });
handlers.prompt({ sessionID: 'ses_root', text: 'synthetic', synthetic: true });
handlers.prompt(undefined);
await flush();
assert.deepEqual(sent, [['/r', { sessionID: 'ses_root', text: 'typed', cwd: '/w', type: 'prompt' }]]);

const failing = createFeedbackPlugin({ root: '/r', forward: () => { throw new Error('boom'); } });
await failing.setup({ session: api({ hook: async (name, handler) => { handlers.f = handler; } }) });
handlers.f({ sessionID: 'ses_root', prompt: { text: 'x' } }); // must not throw
await flush();
await createFeedbackPlugin({ root: '/r' }).setup({}); // no hook API: no-op
console.log('ok');
