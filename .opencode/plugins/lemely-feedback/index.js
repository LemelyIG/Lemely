// Lemely feedback ledger for OpenCode 2 (plugin API: default export { id, setup }).
// Hands each owner-typed prompt to `scripts/agent/feedback capture opencode`, which
// redacts and appends it. Fire and forget: it never delays or alters the prompt, and
// any failure is swallowed. Tagged, synthetic and child-session prompts are never forwarded.
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

// OpenCode 2.3.2 `prompt` hook (SessionPrompt.prepare):
// `{sessionID, messageID, prompt: {text, files?, agents?, skills?}, metadata?, delivery}`.
// `delivery` is only "steer" or "queue" (inbox timing), so it cannot tell typed input from
// programmatic input. Automations and goals set `metadata`; any tagged prompt is skipped.
// Untagged plugin `session.prompt` calls and slash-command template expansions are still
// indistinguishable here; the capture CLI drops Lemely's own continuation texts.
export function promptText(event) {
  if (!event || typeof event !== "object" || event.synthetic) return undefined;
  const meta = event.metadata;
  if (meta && typeof meta === "object" && Object.keys(meta).length) return undefined;
  const prompt = event.prompt;
  if (!prompt || typeof prompt !== "object" || prompt.synthetic) return undefined;
  return typeof prompt.text === "string" && prompt.text.trim() ? prompt.text : undefined;
}

export function payloadFor(event, cwd) {
  const text = promptText(event);
  const session = event?.sessionID;
  if (!text || typeof session !== "string" || !session) return undefined;
  return { sessionID: session, text, cwd, type: "prompt" };
}

// The hook event has no parentID and subagent prompts fire it too. `session.get` returns
// the bare session info in 2.3.2 (`{id, parentID?, ...}`); an SDK-style `{data}` wrapper is
// unwrapped too. Anything else, or a failed lookup, counts as not-root.
export async function isRootSession(ctx, sessionID) {
  const get = ctx?.session?.get;
  if (typeof get !== "function") return false;
  const result = await get.call(ctx.session, { sessionID });
  const info = result && typeof result === "object" && "data" in result ? result.data : result;
  return Boolean(info) && typeof info === "object" && info.id === sessionID && !info.parentID;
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
  return {
    id: "lemely-feedback",
    async setup(ctx) {
      const hook = ctx?.session?.hook;
      if (typeof hook !== "function") return;
      await hook.call(ctx.session, "prompt", (event) => {
        try {
          const payload = payloadFor(event, cwd);
          if (!payload) return;
          isRootSession(ctx, payload.sessionID)
            .then((owner) => {
              if (owner) forward(root, payload);
            })
            .catch(() => {});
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
