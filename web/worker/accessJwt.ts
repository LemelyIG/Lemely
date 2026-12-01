// Proof that Cloudflare Access let this visitor in. Access normally stops
// everyone else before the Worker runs; this check is what keeps the admin proxy
// closed if Access is ever switched off or misconfigured.
// https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/validating-json/
import type { BackgroundWork } from "./robots";

export interface AccessEnv {
	// The Access team host (`<name>.cloudflareaccess.com`) and the Access
	// application's audience tag. Without both, nothing is allowed.
	ACCESS_TEAM_DOMAIN?: string;
	ACCESS_AUD?: string;
}

/** `unavailable`: Access cannot be checked right now (bad config, or no signing keys). */
export type AccessDecision = "allowed" | "denied" | "unavailable";

const TEAM_DOMAIN = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.cloudflareaccess\.com$/;
const AUD = /^[0-9a-f]{64}$/;
const BASE64URL = /^[A-Za-z0-9_-]+$/;
const ALGORITHM = { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" };

const KEYS_TTL_MS = 60 * 60_000;
const REFETCH_GAP_MS = 15_000;
const RETRY_GAP_MS = 5_000;
const FETCH_TIMEOUT_MS = 5_000;
const POLL_MS = 25;
const NBF_LEEWAY_S = 60;
// Access keeps the browser's application token within cookie size limits.
const MAX_TOKEN_LENGTH = 4096;

interface KeyFetch {
	completedAt: number | null;
	succeeded: boolean;
}

// Waiters poll one attempt's state. Pending I/O promises belong to the request
// that started the refresh and can hang if awaited by a different request.
let keys = new Map<string, CryptoKey>();
let keysExpireAt = 0;
let latestFetch: KeyFetch | undefined;

function charBytes(text: string): Uint8Array<ArrayBuffer> {
	return Uint8Array.from(text, (char) => char.charCodeAt(0));
}

function base64UrlBytes(part: string): Uint8Array<ArrayBuffer> {
	if (!BASE64URL.test(part)) throw new Error("not base64url");
	return charBytes(atob(part.replaceAll("-", "+").replaceAll("_", "/")));
}

function isRecord(value: unknown): value is Record<string, unknown> {
	return typeof value === "object" && value !== null && !Array.isArray(value);
}

function jsonPart(part: string): Record<string, unknown> {
	const decoder = new TextDecoder("utf-8", { fatal: true, ignoreBOM: false });
	const value: unknown = JSON.parse(decoder.decode(base64UrlBytes(part)));
	if (!isRecord(value)) throw new Error("not an object");
	return value;
}

function tokenIsCurrent(exp: number, nbf: number | undefined): boolean {
	const now = Date.now() / 1000;
	return Number.isFinite(exp) && exp > now &&
		(nbf === undefined || (Number.isFinite(nbf) && nbf <= now + NBF_LEEWAY_S));
}

interface ParsedToken {
	kid: string;
	exp: number;
	nbf: number | undefined;
	signed: Uint8Array<ArrayBuffer>;
	signature: Uint8Array<ArrayBuffer>;
}

/** The token's parts when everything except its signature holds, else `null`. */
function parseToken(token: string, team: string, aud: string): ParsedToken | null {
	if (token.length > MAX_TOKEN_LENGTH) return null;
	try {
		const [header, payload, signature, ...rest] = token.split(".");
		if (!header || !payload || !signature || rest.length > 0) return null;
		const { alg, kid, crit } = jsonPart(header);
		if (alg !== "RS256" || typeof kid !== "string" || crit !== undefined) return null;
		const { iss, aud: audience, type, sub, exp, nbf } = jsonPart(payload);
		if (iss !== `https://${team}`) return null;
		if (audience !== aud && !(Array.isArray(audience) && audience.includes(aud))) return null;
		if (type !== "app" || typeof sub !== "string" || sub.trim() === "") return null;
		if (typeof exp !== "number" || (nbf !== undefined && typeof nbf !== "number")) return null;
		if (!tokenIsCurrent(exp, nbf)) return null;
		return {
			kid,
			exp,
			nbf,
			signed: charBytes(`${header}.${payload}`),
			signature: base64UrlBytes(signature),
		};
	} catch {
		return null;
	}
}

async function importKey(jwk: unknown): Promise<[string, CryptoKey] | null> {
	if (!isRecord(jwk) || jwk.kty !== "RSA" || jwk.alg !== "RS256") return null;
	const { kid, n, e, use } = jwk;
	if (typeof kid !== "string" || typeof n !== "string" || typeof e !== "string") return null;
	if (use !== undefined && use !== "sig") return null;
	try {
		return [kid, await crypto.subtle.importKey("jwk", { kty: "RSA", n, e }, ALGORITHM, false, ["verify"])];
	} catch {
		return null;
	}
}

async function loadKeys(team: string, signal: AbortSignal): Promise<Map<string, CryptoKey> | null> {
	const res = await fetch(`https://${team}/cdn-cgi/access/certs`, { redirect: "manual", signal });
	if (!res.ok) return null;
	const body: unknown = await res.json();
	if (!isRecord(body) || !Array.isArray(body.keys)) return null;
	const imported = (await Promise.all(body.keys.map(importKey))).filter((entry) => entry !== null);
	return imported.length > 0 ? new Map(imported) : null;
}

/** Replace the held keys on success and start the backoff when the attempt ends. */
async function fetchKeys(team: string, attempt: KeyFetch): Promise<void> {
	const controller = new AbortController();
	let timer: ReturnType<typeof setTimeout> | undefined;
	const timeout = new Promise<null>((resolve) => {
		timer = setTimeout(() => {
			resolve(null);
			controller.abort();
		}, FETCH_TIMEOUT_MS);
	});
	try {
		const fetched = await Promise.race([loadKeys(team, controller.signal), timeout]);
		if (fetched) {
			keys = fetched;
			keysExpireAt = Date.now() + KEYS_TTL_MS;
			attempt.succeeded = true;
		}
	} catch {
		// Keep any unexpired keys when refresh fails.
	} finally {
		if (timer !== undefined) clearTimeout(timer);
		attempt.completedAt = Date.now();
	}
}

function heldKeys(): Map<string, CryptoKey> | null {
	return Date.now() < keysExpireAt ? keys : null;
}

async function signingKey(kid: string, team: string, ctx: BackgroundWork): Promise<CryptoKey | AccessDecision> {
	const held = heldKeys();
	const key = held?.get(kid);
	if (key) return key;

	let attempt = latestFetch;
	if (attempt?.completedAt === null) {
		const deadline = Date.now() + FETCH_TIMEOUT_MS;
		while (attempt.completedAt === null) {
			const remaining = deadline - Date.now();
			if (remaining <= 0) return "unavailable";
			await new Promise((resolve) => setTimeout(resolve, Math.min(POLL_MS, remaining)));
		}
	} else if (!attempt || Date.now() - attempt.completedAt >= (held ? REFETCH_GAP_MS : RETRY_GAP_MS)) {
		attempt = { completedAt: null, succeeded: false };
		latestFetch = attempt;
		const fetching = fetchKeys(team, attempt);
		// Others are waiting on it, so it must outlive this visitor's connection.
		ctx.waitUntil(fetching);
		await fetching;
	}
	return heldKeys()?.get(kid) ?? (attempt.succeeded ? "denied" : "unavailable");
}

export async function checkAccess(
	request: Request,
	env: AccessEnv,
	ctx: BackgroundWork,
): Promise<AccessDecision> {
	const team = env.ACCESS_TEAM_DOMAIN ?? "";
	const aud = env.ACCESS_AUD ?? "";
	if (!TEAM_DOMAIN.test(team) || !AUD.test(aud)) return "unavailable";

	const token = parseToken(request.headers.get("Cf-Access-Jwt-Assertion") ?? "", team, aud);
	if (!token) return "denied";
	const key = await signingKey(token.kid, team, ctx);
	if (typeof key === "string") return key;
	if (!tokenIsCurrent(token.exp, token.nbf)) return "denied";
	try {
		const valid = await crypto.subtle.verify(ALGORITHM.name, key, token.signature, token.signed);
		return valid && tokenIsCurrent(token.exp, token.nbf) ? "allowed" : "denied";
	} catch {
		return "denied";
	}
}
