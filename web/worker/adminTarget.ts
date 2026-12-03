// Which backend an admin Worker path may reach. Exactly two exist, and every
// path this module does not recognise is refused.

import type { AccessEnv } from "./accessJwt";

export interface AdminWorkerEnv extends AccessEnv {
	STAGING_BACKEND_URL: string;
	PRODUCTION_BACKEND_URL: string;
}

export interface AdminTarget {
	backend: string;
	env: "staging" | "production";
	path: string;
}

const TARGET = /^\/api\/(staging|production)(\/.*)?$/;

/**
 * Map `/api/{staging|production}/...` to that backend's `/api/...`, or `null`
 * (a 404) for anything else. `/api/internal/*` is refused in every spelling the
 * backend would route there: those endpoints are for Cloud Scheduler only.
 */
export function resolveAdminTarget(pathname: string, env: AdminWorkerEnv): AdminTarget | null {
	const match = TARGET.exec(pathname);
	if (!match) return null;
	const rest = match[2] ?? "";
	// The backend decodes the path once before routing, so judge the decoded form.
	let decoded: string;
	try {
		decoded = decodeURIComponent(rest);
	} catch {
		return null;
	}
	const segments = decoded.split("/").slice(1);
	if (decoded.includes("\\") || segments.includes("..") || segments.includes(".")) return null;
	if (decoded.includes("//")) return null;
	if (segments[0]?.toLowerCase() === "internal") return null;
	return match[1] === "staging"
		? { backend: env.STAGING_BACKEND_URL, env: "staging", path: `/api${rest}` }
		: { backend: env.PRODUCTION_BACKEND_URL, env: "production", path: `/api${rest}` };
}
