import assert from "node:assert/strict";
import { setTimeout as delay } from "node:timers/promises";
import { CONTINUATION_METADATA, isRootSession, startStop } from "../.opencode/plugins/lemely-recovery/stop.js";

const location = { directory: "/work/repo", workspaceID: "workspace-test" };
const expected = (n, sessionID = "ses_fixture") => Array.from({ length: n }, () => ({
  sessionID,
  text: "Fixture continuation.",
  metadata: { lemely: { source: "stop-hook" } },
}));
const at = (type, sessionID = "ses_fixture") => ({ type, data: { sessionID }, location });
const ROOT = (sessionID) => ({ id: sessionID });

async function run(events, get = async ({ sessionID }) => ROOT(sessionID)) {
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
    session: { get, async prompt(input) { prompts.push(input); return {}; } },
  };
  await startStop(ctx, async (payload) => {
    payloads.push(payload);
    return payload.stop_hook_active ? null : "Fixture continuation.";
  });
  return { payloads, prompts };
}

// OpenCode 2.3.2: turns end with session.execution.succeeded; other workspaces are ignored.
{
  const done = at("session.execution.succeeded");
  const { payloads, prompts } = await run([
    { ...done, location: { ...location, directory: "/work/other" } },
    done, "wait", done, "wait", done,
  ]);
  assert.equal(payloads.length, 3);
  assert.ok(payloads.every(({ sessionID, cwd }) => sessionID === "ses_fixture" && cwd === "/work/repo"));
  assert.deepEqual(prompts, expected(2));
  assert.deepEqual(CONTINUATION_METADATA, { lemely: { source: "stop-hook" } });
}

// The turn after a hook continuation reports stop_hook_active=true; the next one false again.
{
  const done = at("session.execution.succeeded");
  const { payloads } = await run([done, "wait", done, "wait", done, "wait"]);
  assert.deepEqual(payloads.map(({ stop_hook_active }) => stop_hook_active), [false, true, false]);
}

// failed/interrupted never continue, and do not swallow the next successful turn.
{
  const { payloads } = await run([
    at("session.execution.failed"), "wait",
    at("session.execution.interrupted"), "wait",
    at("session.execution.succeeded"), "wait",
  ]);
  assert.equal(payloads.length, 1);
}

// Dedupe per turn: succeeded followed by idle for the same turn decides once.
{
  const { payloads, prompts } = await run([
    at("session.execution.succeeded"), "wait", at("session.idle"), "wait",
  ]);
  assert.equal(payloads.length, 1);
  assert.deepEqual(prompts, expected(1));
}

// interrupted/failed/error followed by idle: no continuation for that turn.
for (const type of ["session.execution.interrupted", "session.execution.failed", "session.error"]) {
  const { payloads, prompts } = await run([at(type), "wait", at("session.idle"), "wait"]);
  assert.equal(payloads.length, 0, type);
  assert.equal(prompts.length, 0, type);
}

// Pre-2.3 bus: session.error is followed by its own session.idle, which is skipped.
{
  const idle = at("session.idle");
  const { payloads, prompts } = await run([at("session.error"), idle, idle, "wait", idle]);
  assert.equal(payloads.length, 2);
  assert.deepEqual(prompts, expected(1));
}

// Child (subagent) sessions and unresolvable sessions are never continued (fail closed).
{
  const gets = {
    child: async ({ sessionID }) => ({ id: sessionID, parentID: "ses_parent" }),
    wrapped: async ({ sessionID }) => ({ data: { id: sessionID, parentID: "ses_parent" } }),
    mismatch: async () => ({ id: "ses_other" }),
    missing: async () => null,
    throws: async () => { throw new Error("boom"); },
  };
  for (const [name, get] of Object.entries(gets)) {
    const { payloads, prompts } = await run([at("session.execution.succeeded"), "wait"], get);
    assert.equal(payloads.length, 0, name);
    assert.equal(prompts.length, 0, name);
  }
  const { payloads } = await run([at("session.execution.succeeded"), "wait"], undefined);
  assert.equal(payloads.length, 1);
  assert.equal(await isRootSession({ session: {} }, "s"), false);
  assert.equal(await isRootSession({ session: { get: async () => ({ data: { id: "s" } }) } }, "s"), true);
}

// A failing prompt or decision never throws; no session API means no-op.
{
  const ctx = {
    location,
    event: { async *subscribe() { yield at("session.execution.succeeded", "s"); await delay(10); } },
    session: { get: async () => ({ id: "s" }), prompt() { throw new Error("boom"); } },
  };
  await startStop(ctx, async () => "x");
  await startStop({ ...ctx, session: {} }, async () => "x");
  await startStop({ location, client: { session: { prompt() {} } }, event: ctx.event }, async () => "x");
  await startStop(ctx, async () => { throw new Error("decide failed"); });
}
console.log("ok");
