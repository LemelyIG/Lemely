import assert from 'node:assert/strict';
import { createFeedbackPlugin, payloadFor, promptText } from '../.opencode/plugins/lemely-feedback/index.js';

assert.equal(promptText({ text: 'hi' }), 'hi');
assert.equal(promptText({ parts: [{ type: 'text', text: 'a' }, { type: 'text', text: 'b', synthetic: true }, { type: 'file' }] }), 'a');
assert.equal(promptText({ text: 'x', synthetic: true }), undefined);
assert.equal(promptText({}), undefined);

assert.deepEqual(payloadFor({ sessionID: 'ses_1', text: 'go' }, {}, '/w'), { sessionID: 'ses_1', text: 'go', cwd: '/w', type: 'prompt' });
assert.equal(payloadFor({ sessionID: 'ses_1', text: 'go', parentID: 'ses_0' }, {}, '/w'), undefined);
assert.equal(payloadFor({ text: 'go' }, { session: { parentID: 'p', id: 's' } }, '/w'), undefined);
assert.equal(payloadFor({ text: 'go' }, {}, '/w'), undefined);

const sent = [];
const plugin = createFeedbackPlugin({ root: '/r', cwd: '/w', forward: (root, payload) => sent.push([root, payload]) });
const handlers = {};
await plugin.setup({ session: { id: 'ses_2', hook: async (name, handler) => { handlers[name] = handler; } } });
handlers.prompt({ text: 'typed' });
handlers.prompt({ text: 'synthetic', synthetic: true });
handlers.prompt(undefined);
assert.deepEqual(sent, [['/r', { sessionID: 'ses_2', text: 'typed', cwd: '/w', type: 'prompt' }]]);

const failing = createFeedbackPlugin({ root: '/r', forward: () => { throw new Error('boom'); } });
await failing.setup({ session: { id: 's', hook: async (name, handler) => { handlers.f = handler; } } });
handlers.f({ text: 'x' }); // must not throw
await createFeedbackPlugin({ root: '/r' }).setup({}); // no hook API: no-op
console.log('ok');
