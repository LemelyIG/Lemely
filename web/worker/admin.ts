// The admin console's Worker (admin.lemelyig.com, wrangler.jsonc `env.admin`).
// It serves the same SPA build as the public Workers, and proxies
// `/api/staging/*` and `/api/production/*` to those two backends only. It is its
// own entry point so that no public Worker can ever run this proxy.
//
// Cloudflare Access protects the hostname, and no request is proxied until its
// Access token is verified here too. Access's cookie and headers are proof of who
// the visitor is, so they stop here: no backend needs them. Nothing is cached and
// nothing is buffered, so the SSE endpoints keep streaming.
import { checkAccess } from "./accessJwt";
import { type AdminTarget, type AdminWorkerEnv, resolveAdminTarget } from "./adminTarget";
import { applySecurityHeaders, proxyRequestFor } from "./proxy";
import type { BackgroundWork } from "./robots";

/** A fixed answer that carries nothing from the request or from an error. */
function refuse(status: number, body: string): Response {
	const res = new Response(body, { status, headers: { "Cache-Control": "no-store" } });
	applySecurityHeaders(res.headers);
	return res;
}

/** The console's own path for a backend redirect, or `null` when it leads anywhere else. */
function consoleLocation(location: string, from: URL, target: AdminTarget): string | null {
	try {
		const to = new URL(location, from);
		if (to.origin !== from.origin || !to.pathname.startsWith("/api/")) return null;
		return `/api/${target.env}${to.pathname.slice("/api".length)}${to.search}${to.hash}`;
	} catch {
		return null;
	}
}

export default {
	async fetch(request: Request, env: AdminWorkerEnv, ctx: BackgroundWork): Promise<Response> {
		const url = new URL(request.url);
		const target = resolveAdminTarget(url.pathname, env);
		if (target === null) return refuse(404, "Not found");

		const access = await checkAccess(request, env, ctx);
		if (access === "unavailable") return refuse(503, "Service unavailable");
		if (access !== "allowed") return refuse(403, "Forbidden");

		let upstream: URL;
		let res: Response;
		try {
			upstream = new URL(target.path + url.search, target.backend);
			// No edge secret: it guards only the public waitlist routes.
			const proxied = proxyRequestFor(request, upstream, request.headers.get("CF-Connecting-IP"), undefined);
			proxied.headers.delete("Cookie");
			for (const name of [...proxied.headers.keys()]) {
				if (name.startsWith("cf-access-")) proxied.headers.delete(name);
			}
			// A redirect is an answer, not a hop: following one would carry the
			// bearer token to whatever host it names.
			res = await fetch(new Request(proxied, { redirect: "manual" }));
		} catch {
			return refuse(502, "Bad gateway");
		}

		const out = new Response(res.body, res);
		out.headers.delete("Set-Cookie");
		const location = out.headers.get("Location");
		if (location !== null) {
			const rewritten = consoleLocation(location, upstream, target);
			if (rewritten === null) out.headers.delete("Location");
			else out.headers.set("Location", rewritten);
		}
		out.headers.set("Cache-Control", "no-store");
		applySecurityHeaders(out.headers);
		return out;
	},
} satisfies ExportedHandler<AdminWorkerEnv>;
