// Lemely recovery context for OpenCode 2 (plugin API: default export { id, setup }).
// Injects the active initiative's STATE.md into every turn and into compaction,
// so a restarted or compacted session resumes from the recorded state.
// The shared CLI owns state selection: it prints nothing when the state is
// absent or ambiguous, and any failure here injects nothing.
import { fileURLToPath } from "node:url";
import { createRecoveryPlugin } from "./recovery.js";

export default createRecoveryPlugin({
  root: fileURLToPath(new URL("../../../", import.meta.url)),
});
