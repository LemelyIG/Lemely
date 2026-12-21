import assert from "node:assert/strict";
import { setTimeout as delay } from "node:timers/promises";
import { startStop } from "../.opencode/plugins/lemely-recovery/stop.js";

const location = { directory: "/work/repo", workspaceID: "workspace-test" };
const idle = { type: "session.idle", data: { sessionID: "ses_fixture" }, location };
const otherLocation = { ...idle, location: { ...location, directory: "/work/other" } };
const error = { ...idle, type: "session.error" };
const payloads = [];
const prompts = [];
const ctx = {
  location,
  event: {
    async *subscribe() {
      yield otherLocation;
      yield error;
      yield idle;
      yield idle;
      await delay(10);
      yield idle;
      await delay(10);
      yield idle;
      await delay(10);
    },
  },
  client: { session: { async prompt(input) { prompts.push(input); } } },
};

const finished = startStop(ctx, async (payload) => {
  payloads.push(payload);
  return payload.stop_hook_active ? null : "Fixture continuation.";
});
await finished;
assert.equal(payloads.length, 3);
assert.deepEqual(payloads.map(({ stop_hook_active }) => stop_hook_active), [false, true, false]);
assert.ok(payloads.every(({ sessionID, cwd }) => sessionID === "ses_fixture" && cwd === "/work/repo"));
assert.deepEqual(prompts, Array.from({ length: 2 }, () => ({
  sessionID: "ses_fixture",
  directory: "/work/repo",
  workspace: "workspace-test",
  parts: [{ type: "text", text: "Fixture continuation." }],
})));
