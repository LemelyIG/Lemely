import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const guard = fileURLToPath(new URL("../../../scripts/agent/hooks/block-secrets", import.meta.url));

export default {
  id: "lemely-secrets",
  async setup(ctx) {
    await ctx.tool.hook("execute.before", async ({ tool, input }) => {
      const result = spawnSync("python3", [guard, "opencode"], {
        input: JSON.stringify({ tool_name: tool, tool_input: input }),
        encoding: "utf8",
        timeout: 8000,
      });
      if (result.status === 2) throw new Error(result.stderr.trim());
    });
  },
};
