import assert from 'node:assert/strict';
import plugin from '../.opencode/plugins/lemely-secrets/index.js';
let before;
await plugin.setup({tool: {hook: async (name, handler) => { if (name === 'execute.before') before = handler; }}});
assert.equal(typeof before, 'function');
await assert.rejects(() => before({tool: 'shell', input: {command: 'cat .env'}}), /BLOCKED/);
await assert.rejects(() => before({tool: 'read', input: {filePath: '.env'}}), /BLOCKED/);
await before({tool: 'shell', input: {command: 'cat README.md'}});
