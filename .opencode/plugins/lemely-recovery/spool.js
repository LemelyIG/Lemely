// Write-only recovery spool for OpenCode (docs/agents/factory-contracts.md section 2).
// Mirrors scripts/agent/factory/spool_write.py: one atomic file per event, redacted
// excerpt, no network, no exec, and every failure is swallowed (fail open).
import { closeSync, chmodSync, fsyncSync, mkdirSync, openSync, renameSync, statSync, unlinkSync, writeSync } from "node:fs";
import { randomBytes } from "node:crypto";
import { homedir } from "node:os";
import { join } from "node:path";

export const HOOK_VERSION = "p1.3-1";
const EXCERPT_MAX = 512;
const REDACTED = "[redacted]";

const SECRET_PATTERNS = [
  /\b[\w-]*(?:token|key|secret|passw(?:or)?d|auth(?:orization)?|credential)[\w-]*\s*[=:]\s*(?:bearer\s+|basic\s+)?\S+/gi,
  /\b(?:bearer|basic)\s+[\w.~+/=-]{8,}/gi,
  /[\w.+-]+@[\w-]+(?:\.[\w-]+)+/g,
  /\beyJ[\w-]+\.[\w-]+\.[\w-]+/g,
  /\b(?:sk|pk|rk)-[\w-]{8,}/g,
  /\b(?:gh[pousr]_|github_pat_|xox[abprs]-|glpat-|npm_)[\w-]{8,}/g,
  /\b(?:AKIA|ASIA)[A-Z0-9]{12,}/g,
  /\bAIza[\w-]{20,}/g,
  /\b[A-Za-z0-9_-]{32,}={0,2}/g,
];

export function excerpt(value) {
  if (typeof value !== "string" || !value.trim()) return null;
  let text = value.replace(/(\/home|\/Users)\/[^/\s]+/g, "$1/[user]");
  for (const pattern of SECRET_PATTERNS) text = text.replace(pattern, REDACTED);
  text = text.replace(/\s+/g, " ").trim().slice(0, EXCERPT_MAX);
  return text || null;
}

export function spoolDir() {
  return process.env.LEMELY_SPOOL_DIR || join(homedir(), ".local", "state", "lemely", "recovery", "spool");
}

const utcIso = (ms) => new Date(ms).toISOString().replace(/\.\d{3}Z$/, "Z");

// Map an OpenCode bus event to a spool event; `errored` is the set of sessions whose
// last turn ended in session.error, so a later session.idle can be marked.
export function buildEvent(event, { cwd, errored, now = Date.now() } = {}) {
  const props = event?.properties;
  const session = props?.sessionID;
  if (typeof session !== "string" || !session) return null;
  let kind;
  let error = null;
  if (event.type === "session.error") {
    kind = "opencode.session_error";
    errored?.add(session);
    const name = typeof props.error?.name === "string" ? props.error.name : null;
    const message = typeof props.error?.data?.message === "string" ? props.error.data.message : null;
    error = [name, message].filter(Boolean).join(": ") || null;
  } else if (event.type === "session.idle" && errored?.delete(session)) {
    kind = "opencode.idle_after_error";
  } else {
    return null;
  }
  return {
    v: 1,
    agent: "opencode",
    session_id: session,
    root_session_id: null,
    cwd: cwd || process.cwd(),
    ts: utcIso(now),
    kind,
    error_text_excerpt: excerpt(error),
    hook_version: HOOK_VERSION,
  };
}

export function writeEvent(event, { directory = spoolDir(), now = Date.now(), rand } = {}) {
  const name = `${now}-opencode-${rand ?? randomBytes(4).toString("hex")}.json`;
  const tmp = join(directory, `.${name}.tmp`);
  try {
    mkdirSync(directory, { recursive: true, mode: 0o700 });
    if (statSync(directory).mode & 0o077) chmodSync(directory, 0o700);
    const fd = openSync(tmp, "wx", 0o600);
    try {
      writeSync(fd, JSON.stringify(event));
      fsyncSync(fd);
    } finally {
      closeSync(fd);
    }
    const final = join(directory, name);
    renameSync(tmp, final);
    return final;
  } catch {
    try {
      unlinkSync(tmp);
    } catch {}
    return null;
  }
}

export function createSpoolHandler({ cwd, directory } = {}) {
  const errored = new Set();
  return async function onEvent(input) {
    try {
      const event = buildEvent(input?.event, { cwd, errored });
      if (event) writeEvent(event, directory ? { directory } : undefined);
    } catch {}
  };
}
