// OpenCode Stop adapter. The shared CLI decides whether to continue an idle session.
import { execFile } from "node:child_process";

const HOOK_TIMEOUT_MS = 550_000;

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
  if (typeof ctx?.event?.subscribe !== "function" || typeof ctx?.client?.session?.prompt !== "function") return;
  const location = ctx.location;
  const continued = new Map();
  const pending = new Map();
  const errored = new Set();
  async function stop(sessionID, directory, workspace, active) {
    if (pending.has(sessionID)) return;
    const token = Symbol();
    pending.set(sessionID, token);
    try {
      const message = await decide({ sessionID, cwd: directory, stop_hook_active: active });
      // Factory counters bound re-entry, as for the native Stop hooks.
      if (!message || pending.get(sessionID) !== token) return;
      continued.set(sessionID, token);
      const clearOnError = () => {
        if (continued.get(sessionID) === token) continued.delete(sessionID);
      };
      // Keep draining the bus while the SDK waits on the next model turn.
      void Promise.resolve(ctx.client.session.prompt({
        sessionID, directory, workspace, parts: [{ type: "text", text: message }],
      })).then((result) => { if (result?.error) clearOnError(); }, clearOnError);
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
      if (event.type === "session.error") {
        // The existing spool listener records both error and its subsequent idle.
        pending.delete(sessionID);
        continued.delete(sessionID);
        errored.add(sessionID);
      } else if (event.type === "session.idle" && !errored.delete(sessionID)) {
        const active = continued.delete(sessionID);
        void stop(sessionID, directory, location?.workspaceID, active);
      }
    }
  } catch {}
  pending.clear();
}
