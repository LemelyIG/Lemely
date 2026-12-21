// OpenCode Stop adapter. The shared CLI decides whether to continue an idle session.
import { execFile } from "node:child_process";

const HOOK_TIMEOUT_MS = 550_000;

// OpenCode 2.3.2 ends a turn with session.execution.succeeded (no session.idle on the bus);
// failed and interrupted turns are never continued. session.idle/session.error are the
// pre-2.3 equivalents.
const DONE = new Set(["session.execution.succeeded", "session.idle"]);
const FAILED = new Set(["session.execution.failed", "session.execution.interrupted", "session.error"]);

// Tag every continuation so the feedback plugin (and any other reader) knows it is not
// owner-typed input.
export const CONTINUATION_METADATA = Object.freeze({ lemely: { source: "stop-hook" } });

// Only owner (root) sessions are continued; subagent children and unknown sessions are not.
export async function isRootSession(ctx, sessionID) {
  const get = ctx?.session?.get;
  if (typeof get !== "function") return false;
  const result = await get.call(ctx.session, { sessionID });
  const info = result && typeof result === "object" && "data" in result ? result.data : result;
  return Boolean(info) && typeof info === "object" && info.id === sessionID && !info.parentID;
}

export function readStop(root, payload) {
  return new Promise((resolve) => {
    const child = execFile(
      "python3", ["scripts/agent/recovery", "stop-hook", "opencode"],
      { cwd: root, encoding: "utf8", timeout: HOOK_TIMEOUT_MS, maxBuffer: 4096 },
      (error, stdout) => {
        try {
          const message = error || !stdout.trim() ? null : JSON.parse(stdout).message;
          resolve(typeof message === "string" ? message : null);
        } catch {
          resolve(null);
        }
      },
    );
    child.stdin.on("error", () => {});
    child.stdin.end(JSON.stringify(payload));
  });
}

export async function startStop(ctx, decide) {
  const session = ctx?.session;
  if (typeof ctx?.event?.subscribe !== "function" || typeof session?.prompt !== "function") return;
  const location = ctx.location;
  const continued = new Map();
  const pending = new Map();
  const failed = new Set();
  // Sessions seen emitting session.execution.*: their turn end is execution.succeeded, so a
  // session.idle for them would be a duplicate end of the same turn.
  const modern = new Set();
  async function stop(sessionID, directory, active) {
    if (pending.has(sessionID)) return;
    const token = Symbol();
    pending.set(sessionID, token);
    try {
      if (!(await isRootSession(ctx, sessionID)) || pending.get(sessionID) !== token) return;
      const message = await decide({ sessionID, cwd: directory, stop_hook_active: active });
      // Factory counters bound re-entry, as for the native Stop hooks.
      if (!message || pending.get(sessionID) !== token) return;
      continued.set(sessionID, token);
      const clearOnError = () => {
        if (continued.get(sessionID) === token) continued.delete(sessionID);
      };
      // Keep draining the bus while the next model turn runs.
      void Promise.resolve(session.prompt({ sessionID, text: message, metadata: CONTINUATION_METADATA }))
        .then((result) => { if (result?.error) clearOnError(); }, clearOnError);
    } catch {
      if (continued.get(sessionID) === token) continued.delete(sessionID);
    } finally {
      if (pending.get(sessionID) === token) pending.delete(sessionID);
    }
  }
  try {
    for await (const event of ctx.event.subscribe({})) {
      if (event?.location && location && (
        event.location.directory !== location.directory || event.location.workspaceID !== location.workspaceID
      )) continue;
      const fields = event?.data ?? event?.properties;
      const sessionID = fields?.sessionID;
      const directory = event?.location?.directory ?? fields?.directory ?? location?.directory;
      if (typeof sessionID !== "string" || typeof directory !== "string") continue;
      const type = event.type;
      if (typeof type === "string" && type.startsWith("session.execution.")) modern.add(sessionID);
      if (FAILED.has(type)) {
        pending.delete(sessionID);
        continued.delete(sessionID);
        // Suppress the idle that ends this failed turn (pre-2.3 or mixed runtimes); modern
        // sessions ignore idle anyway, so their next succeeded turn is not swallowed.
        if (!modern.has(sessionID)) failed.add(sessionID);
      } else if (type === "session.idle" && modern.has(sessionID)) {
        continue;
      } else if (DONE.has(type) && !failed.delete(sessionID)) {
        const active = continued.delete(sessionID);
        void stop(sessionID, directory, active);
      }
    }
  } catch {}
  pending.clear();
}
