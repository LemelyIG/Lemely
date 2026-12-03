// The Worker half of the Cloudflare deploy: Workers Static Assets serves the
// built SPA directly for every request (see wrangler.jsonc's `not_found_handling:
// "single-page-application"`), and the platform router only invokes THIS
// script for paths matching `assets.run_worker_first` (`/api/*`, `/tutors`
// and `/tutors/*` — see wrangler.jsonc). Every request this fetch handler
// sees is therefore either an API call or a tutor page.
//
// Tutor pages (`/tutors`, `/tutors/*`) go to `handleTutorPage` in robots.ts,
// which serves the SPA shell from the ASSETS binding and decides the page's
// `X-Robots-Tag` (SPEC §b.5, decision row 17). Everything else is the API.
//
// This reverse-proxies /api/* to the Cloud Run backend so the browser only
// ever talks to ONE origin (lemelyig.com / staging.lemelyig.com) — the exact
// same-origin, no-CORS shape docs/deployment.md already documents for the
// nginx-fronted local/Docker deploy (see web/nginx.conf), just with
// Cloudflare standing in for nginx. lemely/web/app.py installs no
// CORSMiddleware and this preserves that: the browser never makes a
// cross-origin request, and a Worker's own `fetch()` is a server-to-server
// call the browser's CORS policy never sees.
//
// Streaming passes straight through unbuffered, which the correction
// pipeline's SSE progress endpoints need (web/nginx.conf sets
// `proxy_buffering off` for the same reason). The one exception is the
// public tutoring GETs (P1-P3), which read through `caches.default` for 60 s
// (robots.ts `readThroughPublicCache`); they are small JSON, never SSE, and
// the cache store runs in `ctx.waitUntil` after the response has gone back.
import { applySecurityHeaders, proxyRequestFor } from "./proxy";
import {
	type BackgroundWork,
	handleTutorPage,
	isPublicCacheablePath,
	isTutorPagePath,
	readThroughPublicCache,
} from "./robots";

export interface Env {
	BACKEND_URL: string;
	// Shared secret proving a request came through this Worker (a Worker secret, not a var:
	// `wrangler secret put ORIGIN_SECRET`). Sent to the backend as X-Lemely-Edge-Secret; the
	// backend's `[edge] origin_secret` (LEMELY_EDGE__ORIGIN_SECRET) must hold the same value.
	// Where a route uses the edge guard (the public waitlist routes), the backend refuses a
	// request without it and only then trusts CF-Connecting-IP for per-client rate limits.
	ORIGIN_SECRET?: string;
	// Workers Static Assets (wrangler.jsonc `assets.binding`): the SPA shell
	// for the tutor pages this script serves.
	ASSETS: Fetcher;
}

/**
 * The upstream request for a public read (P1-P3), built from scratch. Its
 * answer may be cached and served to every visitor, so it is fetched as
 * nobody: method GET, no cookie, no `Authorization`, no client header, only
 * the hop's own `X-Forwarded-*`. A redirect is passed back, not followed.
 */
function publicUpstreamRequest(target: URL, clientIp: string | null): Request {
	const headers = new Headers({ "X-Forwarded-Proto": "https" });
	if (clientIp) headers.set("X-Forwarded-For", clientIp);
	return new Request(target, { method: "GET", redirect: "manual", headers });
}

export default {
	async fetch(request: Request, env: Env, ctx: BackgroundWork): Promise<Response> {
		const url = new URL(request.url);

		if (isTutorPagePath(url.pathname)) {
			const page = await handleTutorPage(request, env, ctx);
			applySecurityHeaders(page.headers);
			return page;
		}

		const target = new URL(url.pathname + url.search, env.BACKEND_URL);
		const clientIp = request.headers.get("CF-Connecting-IP");

		// P1-P3 are public and identical for every caller, so a GET of one of
		// them reads through the edge cache, keyed on the full public URL
		// (SPEC §b.5). No other /api/* path is ever cached.
		const res =
			request.method === "GET" && isPublicCacheablePath(url.pathname)
				? await readThroughPublicCache(
						url.href,
						() => fetch(publicUpstreamRequest(target, clientIp)),
						ctx,
					)
				: await fetch(proxyRequestFor(request, target, clientIp, env.ORIGIN_SECRET));

		// `new Response(res.body, res)` streams `res.body` through unread rather
		// than buffering it, so the SSE progress endpoints this comment block
		// already describes keep streaming — only the header set changes. It is
		// also the copy that makes the headers editable: a fetched or cached
		// response's own headers are immutable.
		const out = new Response(res.body, res);
		applySecurityHeaders(out.headers);
		return out;
	},

	// Cron Trigger (wrangler.jsonc `triggers.crons`): keeps the Cloud Run
	// instance from scaling to zero. The backend deploys with min-instances=0,
	// and a cold start there costs ~55s. Cloud Run's request-based billing only
	// charges while a request is being handled, so a health ping every few
	// minutes costs milliseconds of billable time and ~9k requests a month,
	// far under the free tier, unlike min-instances=1.
	async scheduled(_controller: ScheduledController, env: Env, ctx: BackgroundWork): Promise<void> {
		ctx.waitUntil(fetch(new URL("/api/health", env.BACKEND_URL)).then((res) => res.arrayBuffer()));
	},
} satisfies ExportedHandler<Env>;
