// Lemely feedback ledger for OpenCode 2 (plugin API: default export { id, setup }).
// Hands each owner-typed prompt to `scripts/agent/feedback capture opencode`, which
// redacts and appends it. Fire and forget: it never delays or alters the prompt, and
// any failure is swallowed. Synthetic and child-session prompts are never forwarded.
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

export function promptText(event) {
  if (!event || event.synthetic) return undefined;
  if (typeof event.text === "string") return event.text;
  if (typeof event.prompt === "string") return event.prompt;
  const parts = Array.isArray(event.parts) ? event.parts : [];
  const text = parts
    .filter((part) => part?.type === "text" && !part.synthetic)
    .map((part) => part.text)
    .join("\n");
  return text || undefined;
}

export function payloadFor(event, ctx, cwd) {
  const text = promptText(event);
  const session = event?.sessionID ?? event?.sessionId ?? ctx?.session?.id;
  if (!text || typeof session !== "string" || !session) return undefined;
  if (event?.parentID || ctx?.session?.parentID) return undefined; // subagent session
  return { sessionID: session, text, cwd, type: "prompt" };
}

function send(root, payload) {
  const child = spawn("python3", ["-S", "scripts/agent/feedback", "capture", "opencode"], {
    cwd: root,
    stdio: ["pipe", "ignore", "ignore"],
    detached: true,
    windowsHide: true,
  });
  child.on("error", () => {});
  child.stdin.on("error", () => {});
  child.stdin.end(JSON.stringify(payload));
  child.unref();
}

export function createFeedbackPlugin({ root, forward = send, cwd = process.cwd() }) {
  let context;
  return {
    id: "lemely-feedback",
    async setup(ctx) {
      context = ctx;
      const hook = ctx?.session?.hook;
      if (typeof hook !== "function") return;
      await hook.call(ctx.session, "prompt", (event) => {
        try {
          const payload = payloadFor(event, context, cwd);
          if (payload) forward(root, payload);
        } catch {
          // never disturb the session
        }
      });
    },
  };
}

export default createFeedbackPlugin({
  root: fileURLToPath(new URL("../../../", import.meta.url)),
});
