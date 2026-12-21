import { execFile } from "node:child_process";
import { startSpool } from "./spool.js";
import { readStop, startStop } from "./stop.js";

const TIMEOUT_MS = 5000;
const MAX_BUFFER = 1024 * 1024;

// The session id the plugin API hands to the context and compaction hooks; the CLI
// binds initiatives per session, so without it only OPENCODE_SESSION_ID can select one.
export function sessionId(event, ctx) {
  const id = event?.sessionID ?? event?.sessionId ?? event?.session?.id ?? ctx?.session?.id;
  return typeof id === "string" && id ? id : undefined;
}

// `--agent opencode` makes the CLI use only OpenCode's session id, even when OpenCode
// was started from a Claude, Codex or Antigravity shell that exports its own.
export const DEFAULT_COMMAND = [
  "python3",
  "scripts/agent/recovery",
  "--agent",
  "opencode",
  "context",
  "--active",
];

export function readContext(root, command = DEFAULT_COMMAND, session) {
  const [file, ...args] = command;
  const env = session ? { ...process.env, OPENCODE_SESSION_ID: session } : process.env;
  return new Promise((resolve) => {
    try {
      execFile(
        file,
        args,
        { cwd: root, env, encoding: "utf8", timeout: TIMEOUT_MS, maxBuffer: MAX_BUFFER, windowsHide: true },
        (error, stdout) => resolve(error ? "" : String(stdout).trim()),
      );
    } catch {
      resolve("");
    }
  });
}

export function createRecoveryPlugin({ root, command }) {
  let context;

  async function inject(event) {
    if (!event || !Array.isArray(event.system)) return;
    const text = await readContext(root, command, sessionId(event, context));
    if (text) event.system.push({ type: "text", text });
  }

  return {
    id: "lemely-recovery",
    async setup(ctx) {
      context = ctx;
      // Write-only recovery spool: session.error and idle-after-error (spool.js).
      startSpool(ctx);
      void startStop(ctx, (payload) => readStop(root, payload));
      const hook = ctx?.session?.hook;
      if (typeof hook !== "function") return;
      await hook.call(ctx.session, "context", inject);
      await hook.call(ctx.session, "compaction", inject);
    },
  };
}
