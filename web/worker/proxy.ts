// The parts of the reverse-proxy hop that the public Worker (index.ts) and the
// admin Worker (admin.ts) share: the security headers, the edge secret and the
// forwarded request.

/**
 * The five security headers, set on every response a Worker produces.
 * Cloudflare does not apply `public/_headers` to Worker responses, so the
 * /api/* proxies and the tutor pages all rely on this one helper.
 *
 * A7 review fix (addendum L1): was only nosniff + Referrer-Policy — the
 * other three headers `public/_headers`/`nginx.conf` both set were missing
 * on this path entirely, so the Cloudflare deploy target wasn't actually
 * equivalent to the other two despite the ledger claiming it was. Same five
 * values as the other two deploy targets.
 */
function applySecurityHeaders(headers: Headers): void {
	headers.set("X-Content-Type-Options", "nosniff");
	headers.set("Referrer-Policy", "strict-origin-when-cross-origin");
	headers.set("Strict-Transport-Security", "max-age=31536000; includeSubDomains");
	headers.set(
		"Permissions-Policy",
		"camera=(self), microphone=(), geolocation=(), interest-cohort=()",
	);
	// `img-src` allows storage.googleapis.com for the signed-URL avatars
	// (`_avatar_url_for`), and `script-src` allows static.cloudflareinsights.com
	// for Cloudflare's auto-injected Web Analytics beacon; see nginx.conf for
	// the full rationale.
	headers.set(
		"Content-Security-Policy",
		"default-src 'self'; script-src 'self' https://static.cloudflareinsights.com https://challenges.cloudflare.com; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https://storage.googleapis.com; media-src 'self' blob:; font-src 'self'; frame-src https://challenges.cloudflare.com; connect-src 'self'; worker-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'",
	);
}

/**
 * Prove to the backend that this request came through the Worker. Any
 * `X-Lemely-Edge-Secret` or `CF-Connecting-IP` the visitor sent is replaced (or removed when
 * there is no secret / no edge IP), so neither can be forged past the edge.
 */
function stampEdge(headers: Headers, clientIp: string | null, originSecret: string | undefined): void {
	if (originSecret) headers.set("X-Lemely-Edge-Secret", originSecret);
	else headers.delete("X-Lemely-Edge-Secret");
	if (clientIp) headers.set("CF-Connecting-IP", clientIp);
	else headers.delete("CF-Connecting-IP");
}

/** The proxy hop for every /api/* request except index.ts's public reads. */
function proxyRequestFor(
	request: Request,
	target: URL,
	clientIp: string | null,
	originSecret: string | undefined,
): Request {
	// `new Request(url, request)` clones method/headers/body from `request`
	// (standard Fetch API constructor behaviour) while pointing at the new
	// URL; the resulting `.headers` is a fresh, independently-mutable
	// Headers instance, so the deletes/sets below don't touch the original.
	const proxyRequest = new Request(target, request);

	// Drop the inbound Host header rather than forward
	// "lemelyig.com"/"staging.lemelyig.com" to Cloud Run — omitting it lets
	// fetch() set the correct Host for `target` itself (the backend's
	// *.run.app hostname), which is what Cloud Run's front end routes on.
	proxyRequest.headers.delete("host");

	// Mirror what nginx.conf sets for the same reverse-proxy hop, so the
	// backend sees an equivalent client IP / scheme regardless of which
	// proxy fronts it. CF-Connecting-IP is Cloudflare's edge-verified
	// client IP (request.headers can't be spoofed past the edge).
	if (clientIp) {
		proxyRequest.headers.set("X-Real-IP", clientIp);
		proxyRequest.headers.set("X-Forwarded-For", clientIp);
	}
	proxyRequest.headers.set("X-Forwarded-Proto", "https");
	stampEdge(proxyRequest.headers, clientIp, originSecret);
	return proxyRequest;
}

export { applySecurityHeaders, proxyRequestFor };
