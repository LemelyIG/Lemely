import assert from 'node:assert/strict';
import { createFeedbackPlugin, isRootSession, payloadFor, promptText } from '../.opencode/plugins/lemely-feedback/index.js';

// OpenCode 2.3.2 hook shape: { sessionID, messageID, prompt: { text, files? }, metadata?, delivery }.
const typed = (text, extra = {}) => ({ sessionID: 'ses_root', messageID: 'msg_1', prompt: { text, files: [] }, delivery: 'steer', ...extra });
assert.equal(promptText(typed('hi')), 'hi');
assert.equal(promptText(typed('hi', { delivery: 'queue' })), 'hi'); // delivery is timing, not origin
assert.equal(promptText({ sessionID: 's', prompt: { text: 'no files key' } }), 'no files key');
assert.equal(promptText(typed('hi', { metadata: {} })), 'hi');
assert.equal(promptText(typed('run', { metadata: { automation: { id: 'a1' } } })), undefined);
assert.equal(promptText(typed('goal', { metadata: { goal: 'g' } })), undefined);
assert.equal(promptText(typed('stop', { metadata: { lemely: { source: 'stop' } } })), undefined);
assert.equal(promptText({ prompt: { text: '' } }), undefined);
assert.equal(promptText({ prompt: { text: '   ' } }), undefined);
assert.equal(promptText({ prompt: { text: 'x', synthetic: true } }), undefined);
assert.equal(promptText({ prompt: { text: 'x' }, synthetic: true }), undefined);
assert.equal(promptText({ prompt: {} }), undefined);
// Pre-2.3 shapes are not accepted.
assert.equal(promptText({ prompt: 'legacy' }), undefined);
assert.equal(promptText({ text: 'legacy' }), undefined);
assert.equal(promptText({ parts: [{ type: 'text', text: 'legacy' }] }), undefined);
assert.equal(promptText(undefined), undefined);

assert.deepEqual(payloadFor(typed('go'), '/w'), { sessionID: 'ses_root', text: 'go', cwd: '/w', type: 'prompt' });
assert.equal(payloadFor({ prompt: { text: 'go' } }, '/w'), undefined); // no session id

const sessions = {
  ses_root: { id: 'ses_root' },
  ses_child: { id: 'ses_child', parentID: 'ses_root' },
  ses_wrapped: { data: { id: 'ses_wrapped' } },
  ses_wrapped_child: { data: { id: 'ses_wrapped_child', parentID: 'ses_root' } },
  ses_other: { id: 'ses_someone_else' },
};
const api = (extra = {}) => ({
  get: async ({ sessionID }) => {
    if (sessionID === 'ses_boom') throw new Error('lookup failed');
    return sessions[sessionID];
  },
  ...extra,
});
assert.equal(await isRootSession({ session: api() }, 'ses_root'), true);
assert.equal(await isRootSession({ session: api() }, 'ses_child'), false);
assert.equal(await isRootSession({ session: api() }, 'ses_wrapped'), true);
assert.equal(await isRootSession({ session: api() }, 'ses_wrapped_child'), false);
assert.equal(await isRootSession({ session: api() }, 'ses_other'), false);
assert.equal(await isRootSession({ session: api() }, 'ses_missing'), false);
assert.equal(await isRootSession({}, 'ses_root'), false);
await assert.rejects(isRootSession({ session: api() }, 'ses_boom'));

const flush = () => new Promise((resolve) => setImmediate(resolve));

const sent = [];
const plugin = createFeedbackPlugin({ root: '/r', cwd: '/w', forward: (root, payload) => sent.push([root, payload]) });
const handlers = {};
await plugin.setup({ session: api({ hook: async (name, handler) => { handlers[name] = handler; } }) });
// The hook returns synchronously (never awaits the lookup) and returns nothing.
assert.equal(handlers.prompt(typed('typed')), undefined);
handlers.prompt({ sessionID: 'ses_child', prompt: { text: 'You are a subagent spawned by another session.\nReply ok' }, delivery: 'steer' });
handlers.prompt({ sessionID: 'ses_boom', prompt: { text: 'lookup fails' }, delivery: 'steer' });
handlers.prompt(typed('automation', { metadata: { automation: { id: 'a1' } } }));
handlers.prompt({ sessionID: 'ses_root', prompt: { text: 'synthetic', synthetic: true } });
handlers.prompt(undefined);
await flush();
assert.deepEqual(sent, [['/r', { sessionID: 'ses_root', text: 'typed', cwd: '/w', type: 'prompt' }]]);

const failing = createFeedbackPlugin({ root: '/r', forward: () => { throw new Error('boom'); } });
await failing.setup({ session: api({ hook: async (name, handler) => { handlers.f = handler; } }) });
handlers.f(typed('x')); // must not throw
await flush();
await createFeedbackPlugin({ root: '/r' }).setup({}); // no hook API: no-op
console.log('ok');
