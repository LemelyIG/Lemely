// Write-only recovery spool for OpenCode (docs/agents/factory-contracts.md section 2).
// Mirrors scripts/agent/factory/spool_write.py: one atomic file per event, redacted
// excerpt, no network, no exec, and every failure is swallowed (fail open).
import { chmodSync, closeSync, fsyncSync, lstatSync, mkdirSync, openSync, renameSync, unlinkSync, writeFileSync } from "node:fs";
import { randomBytes } from "node:crypto";
import { homedir } from "node:os";
import { isAbsolute, join, normalize } from "node:path";

export const HOOK_VERSION = "p1.3-1";
const EXCERPT_MAX = 512;
const REDACTED = "[redacted]";
// Stricter than [A-Za-z0-9._:-]{1,128}: no leading "-", so an id can never read as a flag.
const SESSION_ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;
const CWD_MAX = 4096;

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

export function validCwd(value) {
  return (
    typeof value === "string" &&
    value.length > 0 &&
    value.length <= CWD_MAX &&
    !value.includes("\0") &&
    isAbsolute(value) &&
    (normalize(value) === value || normalize(value) === value.replace(/\/+$/, ""))
  );
}

function errorText(error) {
  if (typeof error === "string") return error;
  if (!error || typeof error !== "object") return null;
  const name = typeof error.name === "string" ? error.name : null;
  const message = [error.data?.message, error.message].find((m) => typeof m === "string" && m) ?? null;
  return [name, message].filter(Boolean).join(": ") || null;
}

// Map an OpenCode bus event to a spool event. OpenCode 2 delivers `{type, data, location}`
// through ctx.event.subscribe; the v1 shape `{type, properties}` is accepted too. `errored`
// is the set of sessions whose last turn ended in session.error, so a later session.idle
// can be marked. The cwd is the event's own location, then `cwd` (the setup location).
export function buildEvent(event, { cwd, errored, now = Date.now() } = {}) {
  const props = event?.data ?? event?.properties;
  const session = props?.sessionID;
  if (typeof session !== "string" || !SESSION_ID.test(session)) return null;
  const directory = event?.location?.directory ?? props?.directory ?? cwd;
  if (!validCwd(directory)) return null;
  let kind;
  let error = null;
  if (event.type === "session.error") {
    kind = "opencode.session_error";
    errored?.add(session);
    error = errorText(props.error);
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
    cwd: directory,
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
    const info = lstatSync(directory); // refuse a symlinked or foreign-owned spool dir
    if (!info.isDirectory() || (process.getuid && info.uid !== process.getuid())) return null;
    if (info.mode & 0o077) chmodSync(directory, 0o700);
    const fd = openSync(tmp, "wx", 0o600);
    try {
      writeFileSync(fd, JSON.stringify(event));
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
  return function onEvent(event) {
    try {
      const built = buildEvent(event, { cwd, errored });
      if (built) writeEvent(built, directory ? { directory } : undefined);
    } catch {}
  };
}

// OpenCode 2 registers no top-level `event` hook: events arrive on ctx.event.subscribe,
// one setup() per location. Runs in the background; any failure ends it silently.
export function startSpool(ctx, { directory } = {}) {
  const subscribe = ctx?.event?.subscribe;
  if (typeof subscribe !== "function") return null;
  const location = ctx.location;
  const handle = createSpoolHandler({ cwd: location?.directory, directory });
  const controller = new AbortController();
  const sameLocation = (event) =>
    !event?.location ||
    !location ||
    (event.location.directory === location.directory && event.location.workspaceID === location.workspaceID);
  (async () => {
    for await (const event of subscribe.call(ctx.event, { signal: controller.signal })) {
      if (sameLocation(event)) handle(event);
    }
  })().catch(() => {});
  return controller;
}
