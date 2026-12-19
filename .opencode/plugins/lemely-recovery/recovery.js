import { execFile } from "node:child_process";

const TIMEOUT_MS = 5000;
const MAX_BUFFER = 1024 * 1024;

export function readContext(root, command = ["python3", "scripts/agent/recovery", "context", "--active"]) {
  const [file, ...args] = command;
  return new Promise((resolve) => {
    try {
      execFile(
        file,
        args,
        { cwd: root, encoding: "utf8", timeout: TIMEOUT_MS, maxBuffer: MAX_BUFFER, windowsHide: true },
        (error, stdout) => resolve(error ? "" : String(stdout).trim()),
      );
    } catch {
      resolve("");
    }
  });
}

export function createRecoveryPlugin({ root, command }) {
  async function inject(event) {
    if (!event || !Array.isArray(event.system)) return;
    const text = await readContext(root, command);
    if (text) event.system.push({ type: "text", text });
  }

  return {
    id: "lemely-recovery",
    async setup(ctx) {
      const hook = ctx?.session?.hook;
      if (typeof hook !== "function") return;
      await hook.call(ctx.session, "context", inject);
      await hook.call(ctx.session, "compaction", inject);
    },
  };
}
