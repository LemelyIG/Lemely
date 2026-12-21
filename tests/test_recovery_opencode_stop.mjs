import assert from "node:assert/strict";
import { setTimeout as delay } from "node:timers/promises";
import { CONTINUATION_METADATA, startStop } from "../.opencode/plugins/lemely-recovery/stop.js";

const location = { directory: "/work/repo", workspaceID: "workspace-test" };
const expected = (n, sessionID = "ses_fixture") => Array.from({ length: n }, () => ({
  sessionID,
  text: "Fixture continuation.",
  metadata: { lemely: { source: "stop-hook" } },
}));

async function run(events) {
  const payloads = [];
  const prompts = [];
  const ctx = {
    location,
    event: {
      async *subscribe() {
        for (const event of events) {
          if (event === "wait") await delay(10);
          else yield event;
        }
        await delay(10);
      },
    },
    session: { async prompt(input) { prompts.push(input); return {}; } },
  };
  await startStop(ctx, async (payload) => {
    payloads.push(payload);
    return payload.stop_hook_active ? null : "Fixture continuation.";
  });
  return { payloads, prompts };
}

// OpenCode 2.3.2: turns end with session.execution.succeeded; failed/interrupted never continue.
{
  const at = (type, extra = {}) => ({ type, data: { sessionID: "ses_fixture" }, location, ...extra });
  const done = at("session.execution.succeeded");
  const { payloads, prompts } = await run([
    { ...done, location: { ...location, directory: "/work/other" } },
    at("session.execution.failed"),
    at("session.execution.interrupted"),
    done, "wait", done, "wait", done,
  ]);
  assert.equal(payloads.length, 3);
  assert.deepEqual(payloads.map(({ stop_hook_active }) => stop_hook_active), [false, true, false]);
  assert.ok(payloads.every(({ sessionID, cwd }) => sessionID === "ses_fixture" && cwd === "/work/repo"));
  assert.deepEqual(prompts, expected(2));
  assert.deepEqual(CONTINUATION_METADATA, { lemely: { source: "stop-hook" } });
}

// A failed turn does not swallow the next successful one.
{
  const at = (type) => ({ type, data: { sessionID: "ses_fixture" }, location });
  const { payloads } = await run([at("session.execution.failed"), "wait", at("session.execution.succeeded"), "wait"]);
  assert.equal(payloads.length, 1);
}

// Pre-2.3 bus: session.error is followed by its own session.idle, which is skipped.
{
  const idle = { type: "session.idle", data: { sessionID: "ses_fixture" }, location };
  const { payloads, prompts } = await run([{ ...idle, type: "session.error" }, idle, idle, "wait", idle]);
  assert.equal(payloads.length, 2);
  assert.deepEqual(prompts, expected(1));
}

// A failing prompt or decision never throws; no session API means no-op.
{
  const ctx = {
    location,
    event: { async *subscribe() { yield { type: "session.execution.succeeded", data: { sessionID: "s" }, location }; await delay(10); } },
    session: { prompt() { throw new Error("boom"); } },
  };
  await startStop(ctx, async () => "x");
  await startStop({ ...ctx, session: {} }, async () => "x");
  await startStop({ location, client: { session: { prompt() {} } }, event: ctx.event }, async () => "x");
  await startStop(ctx, async () => { throw new Error("decide failed"); });
}
console.log("ok");
