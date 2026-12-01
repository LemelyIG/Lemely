# Admin console PR 1: environments and re-auth Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Serve the existing SPA at `admin.lemelyig.com` with a staging/production switch, fully separate sessions, and a password re-check that yields a 10-minute elevated token.

**Architecture:** A separate Worker entry point proxies `/api/staging/*` and `/api/production/*` to exactly two backends. The SPA picks its API base, session key and `QueryClient` from one `activeEnv()` value; each request fixes that value once. The backend adds `POST /api/auth/reauth`, `require_elevated`, and a startup check that refuses a published, empty or short JWT secret.

**Tech Stack:** Cloudflare Workers + wrangler, React 19, TanStack Query, vitest (node), FastAPI, PyJWT, pytest.

**Spec:** `docs/superpowers/specs/2026-11-29-admin-console-design.md` (passages marked **[corrected]** win over the original).

## Global Constraints

- Work only in `.claude/worktrees/admin-environments` (branch `feat/admin-environments`). Never touch the main checkout. Signed commits (`git commit -S`).
- Run `graphify query "<question>"` before grepping or reading code; check against current source, the graph may be stale. Run `graphify update .` after code changes.
- No migration. `auth_cooldowns.purpose` is a plain string, so a new purpose needs none (`lemely/db/models/auth_cooldowns.py:19-24`).
- Python: `/home/sico/Code/Lemely/.venv/bin/python -m pytest --no-cov`. Run from the worktree root and first prove it imports the worktree: `… -c "import lemely; print(lemely.__file__)"` must print a path under the worktree; otherwise prefix with `PYTHONPATH=$PWD`.
- Web (in `web/`, after `npm ci`): `npx tsc -b`, `npx oxlint`, `npx vitest run`.
- New `.tsx` files under `src/portals` need a Hallmark stamp whose scores were derived by reading the finished file (`web/tests/unit/hallmarkStamp.test.ts`).
- vitest has no DOM (`environment: "node"`, `tests/unit/**/*.test.ts` only). Components are tested with `createElement` + `renderToStaticMarkup`; interaction is covered in Task 13.
- Off the admin host nothing may change: base `/api`, key `lemely.session`, one `queryClient`, persistence on.
- Existing tokens and components, no native selects, no Binny, no typing "production".
- No `settings.environment` in this PR (it does not exist on develop and nothing here needs it).

## Review Focus

1. **A request or refresh that straddles a switch sends one environment's token to the other.** Tests: Task 9.
2. **The proxy reaches an internal route, a third backend, forwards Access credentials, or proxies without a verified Access token.** Tests: Task 5.
3. **A token with no `session_id`, a demoted admin, or another session's elevated token passes `require_elevated`.** Tests: Task 4.
4. **A deployed service starts with a published or empty JWT secret.** Tests: Task 1.
5. **Data or a retry from one environment's query client renders in the other.** Tests: Tasks 8 and 10.

## Settled questions (evidence at `a5465232`)

| Question | Answer |
|---|---|
| API base | `web/src/lib/api.ts:17` `const BASE = "/api"`, used at 138, 278, 350, 379, 493. Raw `/api` fetches outside it: `access-api.ts:50`, `clientErrors.ts:419`, `hooks/useServiceHealth.ts:57`, `waitlist-api.ts:331`, `marketing/contact-api.ts:27`, `sw.ts:187,199`. The last three are public-page or worker code and stay; on the admin host they get 404. |
| Service worker | `sw.ts:113-114` precaches only on `lemelyig.com`/`www`, but `UpdateToast` registers it on every host, and its share-target/push/widget handlers call bare `/api`. Task 10 does not register it on the admin host. |
| Bootstrap of `platform_admin` | Self-signup excludes it (`lemely/web/routers/auth.py:81-95`) and `lemely/web/deps.py:387` says out of band. `.github/workflows/grant-platform-admin.yml` (`scripts/grant_platform_admin.py`) grants it to an existing, verified, unused account. See "User-only steps". |
| Boot with default JWT secret | Nothing stops it. `docs/deployment.md:149-159` says so; `lemely/runtime/config.py:700` is the default; `lemely/web/app.py:138` checks only mail. `deploy.yml:465` renders an unset secret as an empty string. Fixed in Task 1. |

## Approved-mock differences to confirm at review

- Health line shows API latency only; schema revision and pending counts need PR 2 endpoints.
- The danger bar shows `lemelyig.com` instead of the Supabase project ref: the bundle is public, and no endpoint provides the ref.
- Arrow keys move focus in the switch; Enter/Space selects. Arrowing must not enter production.
- Thumb, tint and bar run 450 ms as in the mock; the wave (whole moment) is 650 ms. The thumb uses the `--ease-spring` token, not the mock's `linear()` curve.

---

### Task 1: Refuse to start with a published, empty or short JWT secret

**Files:** Modify `lemely/runtime/config.py:700`, `lemely/web/app.py` (`_lifespan`), `tests/test_access_gate.py:717-743`, `docs/deployment.md:149-159`. Create `tests/test_jwt_secret_startup.py`.

**Interfaces — Produces:** `lemely.runtime.config.DEFAULT_JWT_SECRET: str`; `jwt_secret_problem(secret: str) -> str | None`.

- [ ] **Step 1: Write the failing test**

```python
"""A deployed service never starts with a JWT secret anyone could know or guess."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from lemely.runtime.config import Settings
from lemely.web.app import create_app

DEFAULT = "super-secret-jwt-token-with-at-least-32-characters-long"
STRONG = "unit-test-only-" + "k" * 48


def _start(secret: str, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings.model_validate({"supabase": {"jwt_secret": secret}})
    monkeypatch.setattr("lemely.web.app.get_settings", lambda: settings)
    with TestClient(create_app()):
        pass


@pytest.mark.parametrize("service", ["lemely-backend-production", "lemely-backend-staging", "new"])
@pytest.mark.parametrize(
    "secret",
    [DEFAULT, f"  {DEFAULT}\n", "", "   ", "a" * 31],
)
def test_a_deployed_service_refuses_a_bad_secret(
    service: str, secret: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("K_SERVICE", service)
    with pytest.raises(RuntimeError, match="LEMELY_SUPABASE__JWT_SECRET") as caught:
        _start(secret, monkeypatch)
    if secret.strip():
        assert secret.strip() not in str(caught.value)


def test_a_deployed_service_starts_with_a_strong_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("K_SERVICE", "lemely-backend-production")
    _start(STRONG, monkeypatch)


def test_a_laptop_still_starts_with_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("K_SERVICE", raising=False)
    _start(DEFAULT, monkeypatch)
```

- [ ] **Step 2:** Run `… pytest --no-cov tests/test_jwt_secret_startup.py`. Expected: 15 failed (`DID NOT RAISE`), 2 passed.
- [ ] **Step 3: Implement.** In `config.py` name the one published secret (the same value is in `config.py`, `docker-compose.yml`, `.env.example` and the docs; it stays the field default, read from the constant) and add:

```python
def jwt_secret_problem(secret: str) -> str | None:
    """Why ``secret`` must not sign tokens on a deployed service, or ``None``."""
    stripped = secret.strip()
    if stripped == DEFAULT_JWT_SECRET:
        return "it is the published development default"
    if len(stripped.encode()) < 32:
        return "it is empty or shorter than 32 bytes"
    return None
```

In `_lifespan`, directly after `settings = get_settings()`:

```python
    if os.environ.get("K_SERVICE"):
        problem = jwt_secret_problem(settings.supabase.jwt_secret.get_secret_value())
        if problem is not None:
            raise RuntimeError(f"LEMELY_SUPABASE__JWT_SECRET: {problem}; refusing to start.")
```

- [ ] **Step 4:** Make the existing startup tests pass a strong secret: give `tests/test_access_gate.py::_startup` a copy of its settings with `supabase.jwt_secret` replaced (`settings.model_copy(update={"supabase": settings.supabase.model_copy(update={"jwt_secret": SecretStr("k" * 48)})})`). Their assertions do not change.
- [ ] **Step 5:** Run both files. Expected: all pass. Replace "Nothing in the code refuses to boot…" in `docs/deployment.md` with the new rule.
- [ ] **Step 6: Commit** `feat(auth): refuse to start a deployed service with a weak JWT secret`

### Task 2: Elevated token

**Files:** Modify `lemely/auth/tokens.py` (beside `mint_email_proof_token`, and `__all__`). Create `tests/test_elevated_token.py`.

**Interfaces — Produces:** `ELEVATED_TTL_SECONDS = 600`; `ElevatedClaims(sub: str, session_id: str)` (frozen dataclass); `mint_elevated_token(*, user_id: uuid.UUID, session_id: str, settings: Settings, now: datetime | None = None) -> str`; `decode_elevated_token(token: str, settings: Settings) -> ElevatedClaims` raising `TokenError`.

- [ ] **Step 1: Write the failing test**

```python
"""The elevated token is its own kind: never a bearer, never longer than ten minutes."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from lemely.auth.tokens import (
    TokenError, decode_elevated_token, decode_token, mint_access_token, mint_elevated_token,
)
from lemely.runtime.config import Settings
from lemely.runtime.errors import AuthError

S = Settings.model_validate({"supabase": {"jwt_secret": "a" * 48}})
OTHER = Settings.model_validate({"supabase": {"jwt_secret": "b" * 48}})
UID = uuid.uuid4()


def _mint(**kw: object) -> str:
    return mint_elevated_token(user_id=UID, session_id="sess", settings=S, **kw)  # type: ignore[arg-type]


def test_round_trip_and_ten_minute_life() -> None:
    claims = decode_elevated_token(_mint(), S)
    assert (claims.sub, claims.session_id) == (str(UID), "sess")
    raw = jwt.decode(_mint(), "a" * 48, algorithms=["HS256"], audience="lemely-elevated")
    assert raw["exp"] - raw["iat"] == 600
    assert raw["typ"] == "elevated"


def test_expired_is_refused() -> None:
    with pytest.raises(TokenError):
        decode_elevated_token(_mint(now=datetime.now(UTC) - timedelta(seconds=601)), S)


def test_the_other_environments_secret_is_refused() -> None:
    with pytest.raises(TokenError):
        decode_elevated_token(_mint(), OTHER)


def test_it_is_not_a_bearer_and_a_bearer_is_not_it() -> None:
    with pytest.raises(AuthError):
        decode_token(_mint(), S)
    access = mint_access_token(
        user_id=UID, settings=S, app_role="platform_admin", provider="email", session_id=uuid.uuid4()
    )
    with pytest.raises(TokenError):
        decode_elevated_token(access, S)


@pytest.mark.parametrize("drop", ["exp", "iat", "aud", "typ", "sub", "session_id"])
def test_every_claim_is_required(drop: str) -> None:
    now = int(datetime.now(UTC).timestamp())
    payload = {"sub": str(UID), "session_id": "sess", "aud": "lemely-elevated",
               "typ": "elevated", "iat": now, "exp": now + 60}
    del payload[drop]
    with pytest.raises(TokenError):
        decode_elevated_token(jwt.encode(payload, "a" * 48, algorithm="HS256"), S)


def test_wrong_typ_and_empty_session_are_refused() -> None:
    now = int(datetime.now(UTC).timestamp())
    base = {"sub": str(UID), "session_id": "sess", "aud": "lemely-elevated",
            "typ": "elevated", "iat": now, "exp": now + 60}
    for change in ({"typ": "refresh"}, {"session_id": ""}, {"session_id": None}):
        with pytest.raises(TokenError):
            decode_elevated_token(jwt.encode({**base, **change}, "a" * 48, algorithm="HS256"), S)
```

- [ ] **Step 2:** Run it. Expected: `ImportError: cannot import name 'decode_elevated_token'`.
- [ ] **Step 3:** Implement with the email-proof pair's shape: audience `"lemely-elevated"`, `options={"require": ["exp","iat","aud","typ","sub","session_id"]}`, then check `typ` and that `sub`/`session_id` are non-empty strings. Update the module docstring (a fourth kind).
- [ ] **Step 4:** Run it plus `tests/test_access_gate.py -k bearer`. Expected: pass (decoding stays in `tokens.py`).
- [ ] **Step 5: Commit** `feat(auth): add the elevated token`

### Task 3: `POST /api/auth/reauth`

**Files:** Modify `lemely/auth/service.py` (beside `login`), `lemely/web/deps.py` (cooldown getter, `reset_singletons`, stored-admin dependency), `lemely/web/routers/auth.py`, `lemely/web/schemas_auth.py`, `tests/test_authz_matrix_complete.py` (`EXPECTED`). Create `tests/test_reauth.py`.

**Interfaces:**
- Consumes: `mint_elevated_token`, `ELEVATED_TTL_SECONDS`.
- Produces: `AuthService.verify_password(user_id: uuid.UUID, password: str) -> bool`; `get_reauth_cooldown_store() -> CooldownStoreProtocol` (purpose `"reauth"`, 5 s); `require_stored_platform_admin(...) -> AuthContext`; wire `{password}` → `{elevatedToken: str, expiresInSeconds: 600}`. Errors: 401 stale session, 403 `{"code":"wrong_password"}`, 403 `{"code":"session_required"}`, 403 role, 429.

- [ ] **Step 1: Write the failing test** (`context` builds `create_app()` with the same overrides as `tests/test_access_gate.py::_client`, open access, plus `get_reauth_cooldown_store`; fakes from `tests/auth_fakes.py`)

```python
def _admin(ctx: Ctx, *, role: Role = Role.platform_admin, session: bool = True) -> dict[str, str]:
    user = ctx.gotrue.admin_create_user("admin@lemelyig.com", "right-pw", role.value)
    ctx.mirror.upsert(user.id, email=user.email, role=role)
    ctx.user_id = user.id
    sid = ctx.devices.register_login(user.id).session_id if session else None
    ctx.session_id = str(sid)
    token = mint_access_token(user_id=user.id, settings=ctx.settings, app_role=role.value,
                              provider="email", email=user.email, session_id=sid)
    return {"Authorization": f"Bearer {token}"}


def _post(ctx: Ctx, headers: dict[str, str], password: str = "right-pw"):
    return ctx.client.post("/api/auth/reauth", json={"password": password}, headers=headers)


def test_the_right_password_returns_a_token_bound_to_this_session(ctx: Ctx) -> None:
    res = _post(ctx, _admin(ctx))
    assert res.status_code == 200
    assert res.json()["expiresInSeconds"] == 600
    claims = decode_elevated_token(res.json()["elevatedToken"], ctx.settings)
    assert (claims.sub, claims.session_id) == (str(ctx.user_id), ctx.session_id)


def test_a_wrong_password_is_403_and_says_nothing_about_gotrue(ctx: Ctx) -> None:
    res = _post(ctx, _admin(ctx), "nope")
    assert res.status_code == 403
    assert res.json()["detail"] == {"code": "wrong_password"}


def test_no_bearer_is_401(ctx: Ctx) -> None:
    assert _post(ctx, {}).status_code == 401


@pytest.mark.parametrize("role", [r for r in Role if r is not Role.platform_admin])
def test_every_other_role_is_403(ctx: Ctx, role: Role) -> None:
    assert _post(ctx, _admin(ctx, role=role)).status_code == 403


def test_a_demoted_admin_with_a_live_token_is_403(ctx: Ctx) -> None:
    headers = _admin(ctx)
    ctx.mirror.rows[ctx.user_id].role = Role.teacher
    res = _post(ctx, headers)
    assert res.status_code == 403
    assert "elevatedToken" not in res.text


def test_a_token_without_a_session_is_refused(ctx: Ctx) -> None:
    res = _post(ctx, _admin(ctx, session=False))
    assert (res.status_code, res.json()["detail"]) == (403, {"code": "session_required"})


def test_the_stored_email_is_checked_not_the_tokens(ctx: Ctx) -> None:
    headers = _admin(ctx)
    other = ctx.gotrue.admin_create_user("other@lemelyig.com", "other-pw", "platform_admin")
    ctx.mirror.rows[ctx.user_id].email = other.email  # GoTrue now answers as another user
    assert _post(ctx, headers, "other-pw").status_code == 403


def test_attempts_are_throttled_per_user_including_wrong_ones(ctx: Ctx) -> None:
    ctx.client.app.dependency_overrides[get_reauth_cooldown_store] = lambda s=CooldownStore(
        clock=lambda: datetime.now(UTC), min_seconds=5): s
    headers = _admin(ctx)
    assert _post(ctx, headers, "nope").status_code == 403
    assert _post(ctx, headers).status_code == 429


def test_an_empty_password_is_422(ctx: Ctx) -> None:
    assert _post(ctx, _admin(ctx), "").status_code == 422
```

Override the 429 default argument form with a captured variable if FastAPI reads `s` as a query parameter. Declare `Ctx` as a small dataclass holding `client, gotrue, mirror, devices, settings, user_id, session_id`.

- [ ] **Step 2:** Run. Expected: every case fails (404, or the missing import).
- [ ] **Step 3: Implement.** Order in the route: `require_stored_platform_admin` → `session_id` present → cooldown keyed by `auth.user_id` → `verify_password` → mint. Log `auth.reauth` with `user_id` and `ok` only.

```python
    def verify_password(self, user_id: uuid.UUID, password: str) -> bool:
        """Whether ``password`` is this user's, without minting or writing anything."""
        user = self._mirror.get_by_id(user_id)
        if user is None:
            return False
        try:
            token = self._gotrue.password_grant(user.email, password)
        except AuthError:
            return False
        return token.user.id == user_id
```

```python
def require_stored_platform_admin(
    auth: Annotated[AuthContext, Depends(require_role(Role.platform_admin))],
    mirror: Annotated[UserMirror, Depends(get_user_mirror)],
) -> AuthContext:
    """A platform admin by token *and* by the row: a demoted admin's live token is refused."""
    try:
        user = mirror.get_by_id(uuid.UUID(auth.user_id))
    except ValueError:
        user = None
    if user is None or user.role is not Role.platform_admin:
        raise HTTPException(status_code=403, detail="Your role is not permitted to access this resource")
    return auth
```

Add `("POST", "/api/auth/reauth"): PLATFORM_ADMIN` to `EXPECTED`; add the getter to `reset_singletons`.

- [ ] **Step 4:** Run `tests/test_reauth.py tests/test_authz_matrix_complete.py tests/test_access_gate.py tests/test_auth_router.py`. Expected: pass.
- [ ] **Step 5: Commit** `feat(auth): add POST /api/auth/reauth`

### Task 4: `require_elevated`

**Files:** Modify `lemely/web/deps.py`. Create `tests/test_require_elevated.py`.

**Interfaces — Produces:** `require_elevated(...) -> AuthContext`, reading `X-Lemely-Elevated`; refusal is 403 `{"code": "elevation_required"}`. No product route uses it until PR 3.

- [ ] **Step 1: Write the failing test.** A bare `FastAPI` app with `@app.post("/danger")` depending on `require_elevated` and overrides for settings, devices and mirror. `good` is a token minted for the caller's own user and session. One parametrised refusal test asserting `(403, {"code": "elevation_required"})` for: header missing; empty; garbage; `good` expired by 601 s; another user's token; same user, another live session; signed with another secret; the access token itself. Then:

```python
def test_a_matching_token_passes(ctx): assert call(ctx, ctx.good).status_code == 200
def test_a_bearer_without_a_session_never_passes(ctx):
    # None must not equal a missing claim.
    assert call(ctx, ctx.good, bearer=ctx.sessionless_bearer).status_code == 403
def test_a_signed_out_session_is_401_even_with_a_live_elevated_token(ctx):
    ctx.devices.rows[ctx.sid]["revoked"] = True
    assert call(ctx, ctx.good).status_code == 401
def test_a_demoted_admin_is_403(ctx):
    ctx.mirror.rows[ctx.uid].role = Role.teacher
    assert call(ctx, ctx.good).status_code == 403
def test_an_elevated_token_alone_is_401(ctx):
    assert ctx.client.post("/danger", headers={"X-Lemely-Elevated": ctx.good}).status_code == 401
```

- [ ] **Step 2:** Run. Expected: `ImportError: cannot import name 'require_elevated'`.
- [ ] **Step 3: Implement** on `require_stored_platform_admin`: `auth.session_id is None` → refuse; decode with `decode_elevated_token` (`TokenError` → refuse); compare `sub` and `session_id` with `hmac.compare_digest` on UTF-8 bytes.
- [ ] **Step 4:** Run with `tests/test_access_gate.py`. Expected: pass.
- [ ] **Step 5: Commit** `feat(auth): add require_elevated`

### Task 5: Admin Worker proxy

**[corrected after review]** The snippets below predate the security review; the code and tests in the tree win.

- No edge secrets. `edge_caller` guards only `lemely/web/routers/waitlist.py`. `AdminTarget` is `{backend, env, path}`; a client-sent `X-Lemely-Edge-Secret` is still deleted.
- `web/worker/accessJwt.ts` verifies `Cf-Access-Jwt-Assertion` with WebCrypto before any proxying: 403 for a missing or invalid token, 503 for unset/malformed `ACCESS_TEAM_DOMAIN`/`ACCESS_AUD` or no usable key. Keys are held an hour and refetched at most once a minute. Concurrent requests share one fetch by polling plain module state, because workerd can hang a request that awaits another request's I/O.
- Redirects: `manual`; `Location` is rewritten to `/api/<env>/…` when it stays under the backend's `/api/`, else dropped. An upstream failure is a fixed 502. Every refusal is `no-store` with the security headers.

**Files:** Create `web/worker/proxy.ts` (moved helpers), `web/worker/adminTarget.ts`, `web/worker/admin.ts`, `web/tests/unit/workerAdmin.test.ts`. Modify `web/worker/index.ts`, `web/worker/tsconfig.json` (`include: ["index.ts", "admin.ts"]`), `web/tests/unit/headerParity.test.ts`.

**Interfaces — Produces:**

```ts
// adminTarget.ts
export interface AdminWorkerEnv {
	STAGING_BACKEND_URL: string; PRODUCTION_BACKEND_URL: string;
	ACCESS_TEAM_DOMAIN?: string; ACCESS_AUD?: string;
}
export interface AdminTarget { backend: string; env: "staging" | "production"; path: string }
export function resolveAdminTarget(pathname: string, env: AdminWorkerEnv): AdminTarget | null
```

- [ ] **Step 1: Write the failing test**

```ts
import { afterEach, describe, expect, it, vi } from "vitest"
import admin from "../../worker/admin.ts"
import { resolveAdminTarget } from "../../worker/adminTarget.ts"

const env = {
  STAGING_BACKEND_URL: "https://staging.invalid", PRODUCTION_BACKEND_URL: "https://production.invalid",
  STAGING_ORIGIN_SECRET: "s-secret", PRODUCTION_ORIGIN_SECRET: "p-secret",
}
const ctx = { waitUntil: () => {}, passThroughOnException: () => {} }
afterEach(() => vi.unstubAllGlobals())

describe("resolveAdminTarget", () => {
  it.each([
    ["/api/staging/admin/overview", "https://staging.invalid", "s-secret", "/api/admin/overview"],
    ["/api/production/admin/overview", "https://production.invalid", "p-secret", "/api/admin/overview"],
    ["/api/staging", "https://staging.invalid", "s-secret", "/api"],
  ])("%s", (path, backend, secret, mapped) => {
    expect(resolveAdminTarget(path, env)).toEqual({ backend, secret, path: mapped })
  })

  it.each([
    "/api", "/api/", "/api/me", "/api/internal/x", "/api/stagingx/me", "/api/STAGING/me",
    "/api/preview/me", "/api/https://evil.invalid/me", "/tutors", "/tutors/1", "/", "/platform",
    "/api/staging/internal", "/api/staging/internal/waitlist/digest",
    "/api/production/internal/flashcards/generate", "/api/staging/Internal/x",
    "/api/staging/%69nternal/x", "/api/staging/internal%2Fwaitlist%2Fdigest",
    "/api/staging//internal/x", "/api/staging/%2Finternal/x", "/api/staging/x/..%2Finternal/y",
    "/api/staging/%2E%2E%2Finternal", "/api/staging/x%5Cinternal", "/api/staging/%E0%A4%A",
  ])("refuses %s", (path) => expect(resolveAdminTarget(path, env)).toBeNull())

  it("keeps a path that only looks similar", () => {
    expect(resolveAdminTarget("/api/staging/internals/x", env)?.path).toBe("/api/internals/x")
  })
})

async function send(path: string, headers: Record<string, string> = {}, init: RequestInit = {}) {
  const seen: Request[] = []
  vi.stubGlobal("fetch", (r: Request) => {
    seen.push(r)
    return Promise.resolve(new Response("{}", { headers: { "Set-Cookie": "a=b" } }))
  })
  const res = await admin.fetch(
    new Request(`https://admin.lemelyig.com${path}`, { headers, ...init }), env, ctx)
  return { res, seen }
}

describe("admin Worker", () => {
  it("forwards to the named backend with that backend's secret and the query string", async () => {
    const { seen } = await send("/api/production/me?x=1", { "X-Lemely-Edge-Secret": "forged" })
    expect(seen[0].url).toBe("https://production.invalid/api/me?x=1")
    expect(seen[0].headers.get("X-Lemely-Edge-Secret")).toBe("p-secret")
  })

  it("keeps Authorization and the elevated header, drops cookies and Access credentials", async () => {
    const { seen } = await send("/api/staging/me", {
      Authorization: "Bearer t", "X-Lemely-Elevated": "e", Cookie: "CF_Authorization=jwt",
      "Cf-Access-Jwt-Assertion": "jwt", "Cf-Access-Authenticated-User-Email": "a@b.c",
      "Cf-Access-Client-Secret": "s",
    })
    expect(seen[0].headers.get("Authorization")).toBe("Bearer t")
    expect(seen[0].headers.get("X-Lemely-Elevated")).toBe("e")
    for (const h of ["Cookie", "Cf-Access-Jwt-Assertion", "Cf-Access-Authenticated-User-Email",
      "Cf-Access-Client-Secret"]) expect(seen[0].headers.has(h), h).toBe(false)
  })

  it("never caches, never sets a backend cookie, and sets the security headers", async () => {
    const { res } = await send("/api/staging/tutoring/tutors")
    expect(res.headers.get("Cache-Control")).toBe("no-store")
    expect(res.headers.has("Set-Cookie")).toBe(false)
    expect(res.headers.get("X-Content-Type-Options")).toBe("nosniff")
  })

  it.each(["/api/me", "/tutors/1", "/api/staging/internal/waitlist/digest"])(
    "answers 404 for %s without any upstream request", async (path) => {
      const { res, seen } = await send(path)
      expect(res.status).toBe(404)
      expect(res.headers.get("X-Content-Type-Options")).toBe("nosniff")
      expect(seen).toHaveLength(0)
    })
})
```

- [ ] **Step 2:** `npx vitest run tests/unit/workerAdmin.test.ts`. Expected: cannot resolve `../../worker/admin.ts`.
- [ ] **Step 3: Implement.** Move `applySecurityHeaders`, `stampEdge`, `proxyRequestFor` to `proxy.ts` unchanged, as plain functions with one `export { … }` at the end (`headerParity`'s regex matches a column-0 `function`). Entry points export only `default` and types.

```ts
// adminTarget.ts
const TARGET = /^\/api\/(staging|production)(\/.*)?$/;

export function resolveAdminTarget(pathname: string, env: AdminWorkerEnv): AdminTarget | null {
	const match = TARGET.exec(pathname);
	if (!match) return null;
	const rest = match[2] ?? "";
	// The backend decodes the path once before routing, so judge the decoded form.
	let decoded: string;
	try { decoded = decodeURIComponent(rest); } catch { return null; }
	const segments = decoded.split("/").slice(1);
	if (decoded.includes("\\") || segments.includes("..") || segments.includes(".")) return null;
	if (decoded.includes("//")) return null;
	if (segments[0]?.toLowerCase() === "internal") return null;
	return match[1] === "staging"
		? { backend: env.STAGING_BACKEND_URL, secret: env.STAGING_ORIGIN_SECRET, path: `/api${rest}` }
		: { backend: env.PRODUCTION_BACKEND_URL, secret: env.PRODUCTION_ORIGIN_SECRET, path: `/api${rest}` };
}
```

`admin.ts`: `null` → 404 with the security headers; otherwise `proxyRequestFor(...)`, delete `Cookie` and every header starting `cf-access-`, fetch, copy the response unbuffered, delete `Set-Cookie`, set `Cache-Control: no-store`, apply the security headers.

- [ ] **Step 4:** `headerParity.test.ts`: read the helper from `proxy.ts`; "outside" = `proxy.ts` minus helper + `index.ts` + `admin.ts`; `index.ts` keeps exactly 2 calls, and `admin.ts` must have at least 1.
- [ ] **Step 5:** `npx vitest run tests/unit/workerAdmin.test.ts tests/unit/workerEdgeSecret.test.ts tests/unit/workerTutorRobots.test.ts tests/unit/headerParity.test.ts && npx tsc -b`. Expected: pass.
- [ ] **Step 6: Commit** `feat(worker): add the admin proxy`

### Task 6: wrangler env and deploy job

**[corrected after review]** The snippets below predate the security review; the code and tests in the tree win.

- No "Push admin Worker edge secret" step; a test asserts that no admin secret is pushed.
- `env.admin.vars` also holds `ACCESS_TEAM_DOMAIN` and `ACCESS_AUD`, both `""`. `deploy-admin` starts with "Check the Access settings", which refuses an empty or malformed repository variable (`CLOUDFLARE_ACCESS_TEAM_DOMAIN`, `ADMIN_ACCESS_AUD`) and hands only checked values to the deploy command.
- The last step requires the configured team's login redirect on `/`, `/api/staging/health` and `/api/production/health`, and fails at once on any 200. The tests run both shell steps with stubs.

**Files:** Modify `web/wrangler.jsonc`, `web/package.json` (`"cf:deploy:admin"`), `.github/workflows/deploy.yml`, `tests/test_deploy_headers.py:419`. Create `tests/test_deploy_admin_wiring.py`.

- [ ] **Step 1: Write the failing test** (load YAML as in `tests/test_deploy_edge_secret_wiring.py`; reuse `_strip_jsonc_comments`)

```python
ADMIN = json.loads(_strip_jsonc_comments((WEB / "wrangler.jsonc").read_text("utf-8")))["env"]["admin"]


def test_the_admin_worker_is_reachable_only_on_its_access_protected_hostname() -> None:
    assert ADMIN["name"] == "lemely-web-admin"
    assert ADMIN["main"] == "worker/admin.ts"
    assert ADMIN["workers_dev"] is False
    assert ADMIN["preview_urls"] is False
    assert ADMIN["routes"] == [{"pattern": "admin.lemelyig.com", "custom_domain": True}]
    assert set(ADMIN["vars"]) == {"STAGING_BACKEND_URL", "PRODUCTION_BACKEND_URL"}
    assert all(v.endswith(".invalid") for v in ADMIN["vars"].values())


def test_deploy_admin_is_production_only_opt_in_and_after_the_smoke_test() -> None:
    job = JOBS["deploy-admin"]
    assert set(job["needs"]) == {"resolve-env", "smoke-test"}
    assert "needs.resolve-env.outputs.environment == 'production'" in job["if"]
    assert "vars.ADMIN_CONSOLE_ENABLED == 'true'" in job["if"]


def test_deploy_admin_passes_two_different_canonical_urls() -> None:
    text = json.dumps(JOBS["deploy-admin"])
    assert "lemely-backend-staging" in text and "lemely-backend-production" in text
    assert "deploy --env admin" in text
    assert "--var STAGING_BACKEND_URL:" in text and "--var PRODUCTION_BACKEND_URL:" in text
    assert "*---*" in text  # tag URLs refused, as in deploy-frontend


def test_deploy_admin_fails_when_access_does_not_intercept() -> None:
    step = {s.get("name"): s for s in JOBS["deploy-admin"]["steps"]}["Prove Cloudflare Access is on"]
    assert "cloudflareaccess.com" in step["run"] and "exit 1" in step["run"]
```

Change `test_deploy_headers.py` to `["admin", "production", "staging"]`; the "no env overrides assets" loop stays.

- [ ] **Step 2:** Run both. Expected: `KeyError: 'admin'` and the list mismatch.
- [ ] **Step 3: Implement.** Copy `deploy-frontend`'s auth, gcloud, `npm ci`, `npm run build -- --mode production` and wrangler-action steps. Resolve both URLs in one step, refusing empty, tag, or equal URLs. Last step: up to 30 tries × 10 s of `curl -s -o /dev/null -w '%{http_code} %{redirect_url}' https://admin.lemelyig.com/api/staging/health`; succeed only on a 302 to `*.cloudflareaccess.com`; on 200 print `::error::` and `exit 1` immediately; otherwise `exit 1` after the last try.
- [ ] **Step 4:** Run `tests/test_deploy_admin_wiring.py tests/test_deploy_headers.py tests/test_deploy_edge_secret_wiring.py tests/test_deploy_indexnow_wiring.py`, then in `web/`: `npm run build && npx wrangler deploy --env admin --dry-run`. Expected: pass; the dry run lists `STAGING_BACKEND_URL`, `PRODUCTION_BACKEND_URL` and `ASSETS`, and no `BACKEND_URL`.
- [ ] **Step 5: Commit** `ci: deploy the admin Worker behind an opt-in and an Access check`

### Task 7: `adminEnv`, first paint and theme

**Files:** Create `web/src/lib/adminEnv.ts`, `web/tests/unit/support/adminHost.ts`, `web/tests/unit/adminEnv.test.ts`. Modify `web/public/shell-init.js`, `web/vite.config.ts` (dev proxy), `web/tests/unit/themeInit.test.ts`.

**Interfaces — Produces:**

```ts
export type AdminEnv = "staging" | "production"
export const ADMIN_ENVS: readonly AdminEnv[]
export function isAdminHost(): boolean                 // admin.lemelyig.com, or admin.localhost in dev
export function getAdminEnv(): AdminEnv                // memory first, then sessionStorage, else "staging"
export function setAdminEnv(env: AdminEnv): void       // memory + sessionStorage + root data-admin-env + notify
export function subscribeAdminEnv(fn: () => void): () => void
export function activeEnv(): AdminEnv | null           // null off the admin host
export function apiBase(env?: AdminEnv | null): string // "/api" off the admin host
```

`tests/unit/support/adminHost.ts`: `stubHost(hostname)` stubs `location`, `localStorage`, `sessionStorage` (Maps) and calls `vi.resetModules()`; returns both Maps.

- [ ] **Step 1: Write the failing test** (each case: `stubHost(...)`, then `await import("@/lib/adminEnv")`)

```ts
it("leaves every other host on /api", async () => {
  for (const host of ["lemelyig.com", "staging.lemelyig.com", "localhost", "admin.lemelyig.com.evil.com"]) {
    stubHost(host); const m = await load()
    expect([m.isAdminHost(), m.activeEnv(), m.apiBase(), m.apiBase("production")])
      .toEqual([false, null, "/api", "/api"])
  }
})
it("starts a new tab in staging", async () => {
  stubHost("admin.lemelyig.com"); const m = await load()
  expect([m.getAdminEnv(), m.apiBase(), m.apiBase("production")])
    .toEqual(["staging", "/api/staging", "/api/production"])
})
it("treats a stored value it did not write as staging", async () => {
  const { session } = stubHost("admin.lemelyig.com"); session.set("lemely.admin.env", "../internal")
  expect((await load()).apiBase()).toBe("/api/staging")
})
it("keeps the choice per tab, never in localStorage", async () => {
  const { session, local } = stubHost("admin.lemelyig.com"); const m = await load()
  const seen = vi.fn(); m.subscribeAdminEnv(seen); m.setAdminEnv("production")
  expect(session.get("lemely.admin.env")).toBe("production")
  expect(local.size).toBe(0)
  expect(seen).toHaveBeenCalledOnce()
  session.set("lemely.admin.env", "staging")       // devtools edit: memory stays the truth
  expect(m.apiBase()).toBe("/api/production")
})
it("works when storage throws", async () => { stubHost("admin.lemelyig.com", { throws: true })
  const m = await load(); m.setAdminEnv("production"); expect(m.getAdminEnv()).toBe("production") })
```

`themeInit.test.ts`, executed cases: a session under `lemely.session.staging` or `lemely.session.production` alone counts as signed in; `data-admin-env` is set from sessionStorage on `admin.lemelyig.com` (staging when absent or invalid) and absent on any other host.

- [ ] **Step 2:** Run. Expected: module not found; theme cases fail.
- [ ] **Step 3: Implement.** In `shell-init.js` check the three session keys, and set `data-admin-env` in its own try/catch. In `vite.config.ts`, list `/api/staging` and `/api/production` before `/api`, each rewriting to `/api` on `127.0.0.1:8000`.
- [ ] **Step 4:** Run `adminEnv.test.ts themeInit.test.ts`, `npx tsc -b`. Expected: pass.
- [ ] **Step 5: Commit** `feat(web): add the admin environment value`

### Task 8: Per-environment sessions and query clients

**Files:** Modify `web/src/lib/queryClient.ts`, `web/src/lib/auth/storage.ts`, `web/src/lib/auth/AuthContext.tsx`, `web/src/lib/auth/RequireAuth.tsx` (call sites), `web/src/lib/theme/useTheme.ts:67,153`, `web/tests/unit/sessionCaches.test.ts`. Create `web/tests/unit/adminSessions.test.ts`.

**Interfaces — Produces** (env defaults to `activeEnv()` everywhere):

```ts
// queryClient.ts
export function queryClientFor(env: AdminEnv | null): QueryClient
export const queryClient: QueryClient            // === queryClientFor(null)
// storage.ts
getSession(env?); setSession(session, env?); clearSession(env?); hasAnySession(): boolean
endSession(caches?, env?): Promise<void>; endAllSessions(caches?): Promise<void>
markSessionExpired(role?, env?); takeSessionExpired(env?); peekSessionExpired(env?); peekExpiredRole(env?)
interface SessionCaches { clearQueries: (env: AdminEnv | null) => void; /* rest unchanged */ }
```

- [ ] **Step 1: Write the failing test**

```ts
const s = (t: string) => ({ accessToken: t, refreshToken: null, userId: t, role: "platform_admin" })

it("uses the plain key off the admin host", ...)          // local has only "lemely.session"
it("keeps the two sessions under separate keys", async () => {
  storage.setSession(s("st"), "staging"); storage.setSession(s("pr"), "production")
  expect([...local.keys()].sort()).toEqual(["lemely.session.production", "lemely.session.staging"])
  expect(storage.getSession("staging")?.accessToken).toBe("st")
  expect(storage.getSession("production")?.accessToken).toBe("pr")
})
it("never falls back to the other session or to the plain key", async () => {
  local.set("lemely.session", JSON.stringify(s("legacy"))); storage.setSession(s("st"), "staging")
  expect(storage.getSession("production")).toBeNull()
})
it("ending one environment leaves the other signed in and its cache intact", async () => {
  /* both signed in; */ await storage.endSession(caches, "production")
  expect(storage.getSession("production")).toBeNull()
  expect(storage.getSession("staging")).not.toBeNull()
  expect(caches.clearQueries).toHaveBeenCalledExactlyOnceWith("production")
})
it("signing out ends both", async () => { await storage.endAllSessions(caches)
  expect(storage.hasAnySession()).toBe(false)
  expect(caches.clearQueries.mock.calls.map((c) => c[0]).sort()).toEqual(["production", "staging"]) })
it("notifies listeners only about the active environment", async () => {
  const seen = vi.fn(); storage.subscribeToSession(seen)
  storage.setSession(s("pr"), "production"); expect(seen).not.toHaveBeenCalled()
  storage.setSession(s("st"), "staging"); expect(seen).toHaveBeenCalledOnce()
})
it("tells listeners the new environment's session on a switch", async () => {
  storage.setSession(s("pr"), "production"); const seen = vi.fn(); storage.subscribeToSession(seen)
  adminEnv.setAdminEnv("production"); expect(seen).toHaveBeenLastCalledWith(s("pr"))
})
it("splits the expired flag", async () => { storage.markSessionExpired("platform_admin", "production")
  expect(storage.peekSessionExpired("staging")).toBe(false)
  expect(storage.takeSessionExpired("production")).toBe(true) })
it("shares one device id", async () => { const a = storage.getDeviceId()
  adminEnv.setAdminEnv("production"); expect(storage.getDeviceId()).toBe(a) })
it("gives each environment its own query client", async () => {
  const { queryClient, queryClientFor } = await import("@/lib/queryClient")
  queryClientFor("staging").setQueryData(["x"], 1)
  expect(queryClientFor("production").getQueryData(["x"])).toBeUndefined()
  expect(queryClientFor("staging")).toBe(queryClientFor("staging"))
  expect(queryClientFor(null)).toBe(queryClient)
})
```

- [ ] **Step 2:** Run. Expected: fails on missing exports.
- [ ] **Step 3: Implement.** `logout` calls `endAllSessions`. Every `AuthContext` mutation that mints a session (`login`, `signup`, `parentSignup`) returns `env: activeEnv()` from `onMutate`, and `onSuccess` calls `setSession(next, ctx.env)`, updating React state only if `ctx.env === activeEnv()`. `useTheme` uses `hasAnySession()` in both places. `removePersistedQueries`/`clearUploadQueue` stay as they are (no-ops for an empty store).
- [ ] **Step 4:** Run `adminSessions sessionCaches sessionExpiry sessionRefresh requireAuth themeInit` tests and `npx tsc -b`. Expected: pass, existing expectations unchanged apart from `clearQueries`'s argument.
- [ ] **Step 5: Commit** `feat(web): keep sessions and query caches per environment`

### Task 9: Every request keeps the environment it started in

**Files:** Modify `web/src/lib/api.ts`, `web/src/lib/access-api.ts:50`, `web/src/lib/clientErrors.ts:419`, `web/src/lib/hooks/useServiceHealth.ts:57` (these three: `` `${apiBase()}/…` ``). Create `web/tests/unit/adminApi.test.ts`.

**Interfaces — Produces:** `request<T>(path, init?: RequestInit & { env?: AdminEnv }, fallback?)`; `env` is removed before `fetch`.

- [ ] **Step 1: Write the failing test** (fetch stub records `[url, Authorization]`; `live()`/`dead()` tokens as in `sessionRefresh.test.ts`)

```ts
it("uses the active environment's base and token", ...)    // ["/api/staging/me", "Bearer st"]
it("an override uses that environment's base and token", async () => {
  await api.request("/me", { env: "production" })
  expect(calls).toEqual([["/api/production/me", "Bearer pr"]])
})
it("an override with no session sends no token at all", ...) // ["/api/production/me", null]
it("a switch during a refresh changes nothing about the request in flight", async () => {
  signIn("staging", dead(), "st-refresh"); signIn("production", prToken)
  const pending = api.request("/me")            // pre-emptive refresh is now waiting
  adminEnv.setAdminEnv("production")
  releaseRefresh({ accessToken: stNew, refreshToken: "st-refresh", userId: "u", role: "platform_admin" })
  await pending
  expect(calls.map((c) => c[0])).toEqual(["/api/staging/auth/refresh", "/api/staging/me"])
  expect(calls[1][1]).toBe(`Bearer ${stNew}`)
  expect(storage.getSession("production")?.accessToken).toBe(prToken)
  expect(storage.getSession("staging")?.accessToken).toBe(stNew)
})
it("a switch between a 401 and its replay replays to the original environment", ...)
it("refreshes the two environments independently, once each", async () => {
  await Promise.all([api.request("/a"), api.request("/b"),
    api.request("/a", { env: "production" }), api.request("/b", { env: "production" })])
  expect(refreshUrls.sort()).toEqual(["/api/production/auth/refresh", "/api/staging/auth/refresh"])
})
it("a refused refresh ends only that environment", ...)     // production 401 → staging session kept, flag on production only
it("applies the same rule to fetchBlobUrl, streamActivity and uploadWithProgress", ...) // one switch-mid-flight case each
it("never forwards the env option to fetch", ...)           // init has no `env` key
it("is unchanged off the admin host", ...)                  // "/api/me", lemely.session; env override ignored
```

Write each listed case in full in the style of the bodies shown; the comment states its exact assertion.

- [ ] **Step 2:** Run. Expected: fails with `/api/me` URLs.
- [ ] **Step 3: Implement.** Delete `BASE`. `request`, `fetchBlobUrl`, `streamActivity`, `uploadWithProgress` each start with `const env = … ?? activeEnv()` before any `await` and pass it to `tokenForRequest(env)`, `refreshSession(env)`, `performRefresh(env)`, `sendXhr(env, …)`, `authHeaders`. `refreshInFlight` becomes `Map<AdminEnv | null, Promise<RefreshOutcome>>`. `streamActivity` is a generator: capture `env` in a non-generator wrapper so it is fixed at call time, not at first `next()`. No default token lookup may remain in `authHeaders`.
- [ ] **Step 4:** Run `adminApi sessionRefresh apiAccessRestricted uploadWithProgress serviceHealth`, and `grep -n '"/api' src/lib/api.ts` (no output). Expected: pass.
- [ ] **Step 5: Commit** `feat(web): pin each request to one environment`

### Task 10: Switching, provider root, startup wiring

**Files:** Create `web/src/lib/adminEnvSwitch.ts`, `web/src/portals/admin/env/AdminRoot.tsx`, `web/tests/unit/adminEnvSwitch.test.ts`. Modify `web/src/main.tsx`.

**Interfaces — Produces:** `switchAdminEnv(next: AdminEnv, fadeOut?: () => Promise<void>): Promise<"switched" | "same" | "busy">`; `<AdminRoot>{children}</AdminRoot>`.

- [ ] **Step 1: Write the failing test**

```ts
it("does nothing for the current environment", ...)            // "same", no notify
it("refuses while a save is in flight, and stays put", async () => {
  startPendingMutation(queryClientFor("staging"))
  expect(await switchAdminEnv("production")).toBe("busy")
  expect(getAdminEnv()).toBe("staging")
})
it("checks again after the fade", async () => {
  expect(await switchAdminEnv("production", async () => startPendingMutation(queryClientFor("staging")))).toBe("busy")
  expect(getAdminEnv()).toBe("staging")
})
it("stops the old client's retry from fetching in the new environment", async () => {
  vi.useFakeTimers(); const bases: string[] = []
  void queryClientFor("staging").fetchQuery({ queryKey: ["q"], retry: 3, retryDelay: 50,
    queryFn: () => { bases.push(apiBase()); throw new Error("x") } }).catch(() => {})
  await vi.advanceTimersByTimeAsync(0)
  await switchAdminEnv("production"); await vi.advanceTimersByTimeAsync(1000)
  expect(bases).toEqual(["/api/staging"])
})
```

A source test on `main.tsx`: `registerPushClientBridge`, `setAccessRestrictedHandler`, `registerWidgetClientBridge`, `installFileHandlerBridge` are called only inside `if (!isAdminHost())`; `<PushAutoEnable` and `<UpdateToast` render only when `!isAdminHost()`; the admin branch renders `AdminRoot` and never `PersistQueryClientProvider`.

- [ ] **Step 2:** Run. Expected: module not found.
- [ ] **Step 3: Implement.** `switchAdminEnv`: same → `"same"`; `isMutating() > 0` → `"busy"`; await `fadeOut`; re-check; `await client.cancelQueries()`; re-check; `setAdminEnv(next)`. `AdminRoot` reads the env with `useSyncExternalStore(subscribeAdminEnv, getAdminEnv)` and renders `<QueryClientProvider key={env} client={queryClientFor(env)}>` around `AuthProvider` and below, so every observer remounts. An `sr-only` `role="status"` outside the key announces "Staging environment" / "Production environment". `setAccessRestrictedHandler` is skipped because it would end the active session for a refusal from the other one; the 403 still reaches the screen as an `ApiError`.
- [ ] **Step 4:** Run the test, `offlineWiring`, `serviceWorkerUpdate`, `hallmarkStamp`, `npx tsc -b`. Expected: pass.
- [ ] **Step 5: Commit** `feat(web): switch environments with separate providers`

### Task 11: Inline sign-in and route fence

**Files:** Create `web/src/portals/admin/env/AdminSignIn.tsx`, `web/tests/unit/adminAuthGate.test.ts`. Modify `web/src/lib/auth/RequireAuth.tsx`, `web/src/routes.tsx` (`Root`, `LoginRoute`, `SessionEndedRoute`).

**Interfaces — Produces:** pure `adminGate(input: { session: Session | null; stranded: boolean; allowedRoles: readonly string[] }): "sign-in" | "wrong-role" | "elsewhere" | "allow"` exported from `RequireAuth.tsx`'s sibling `web/src/lib/auth/adminGate.ts`.

- [ ] **Step 1: Write the failing test**

```ts
it.each([
  [null, false, ["platform_admin"], "sign-in"],
  [admin, true, ["platform_admin"], "sign-in"],
  [student, false, ["platform_admin"], "wrong-role"],
  [student, false, ["student"], "elsewhere"],        // no other portal exists on this host
  [null, false, ["student"], "elsewhere"],
  [admin, false, ["platform_admin"], "allow"],
  [admin, false, ALL_ROLES, "allow"],                // /settings
  [student, false, ALL_ROLES, "wrong-role"],
])("%o", (session, stranded, allowedRoles, out) => expect(adminGate({ session, stranded, allowedRoles })).toBe(out))
```

Rendered with `renderToStaticMarkup` on the admin host: `AdminSignIn` contains "Sign in to staging" / "Sign in to production" for the active env, both environment radios, and no link to `/signup` or `/`; after `markSessionExpired(_, "production")` the expiry line shows in production only; with `wrongRole` it says "This account can’t use the admin console."

- [ ] **Step 2:** Run. Expected: module not found.
- [ ] **Step 3: Implement.** On the admin host `RequireAuth` maps `adminGate`: `sign-in`/`wrong-role` → lazy `<AdminSignIn>`, `elsewhere` → `<Navigate to="/platform" replace />`. A stranded session still calls `endSession`/`markSessionExpired` for its env. `wrong-role` offers "Use another account" (`endSession()` for this env only). `Root`, `LoginRoute`, `SessionEndedRoute` → `<Navigate to="/platform" replace />` on the admin host. The form reuses `useAuth().login`, `Input`, `Button`, `DeviceLimitNotice`, `signInFailureMessage`; no navigation after success (the guard re-renders). Clear the password on failure and on unmount.
- [ ] **Step 4:** Run `adminAuthGate requireAuth adminRoutes marketing hallmarkStamp`, `npx tsc -b`. Expected: pass.
- [ ] **Step 5: Commit** `feat(web): sign in to each environment inline`

### Task 12: Environment switch, danger bar, tint

**Files:** Create `web/src/portals/admin/env/EnvSwitch.tsx`, `DangerBar.tsx`, `admin-env.css`, `web/tests/unit/adminEnvUi.test.ts`. Modify `web/src/portals/admin/index.tsx` (`Sidebar`, `NavDrawer` content, `AdminTopBar`, `AdminLayout`), `AdminSignIn.tsx`.

**Interfaces — Consumes:** `switchAdminEnv`, `usePrefersReducedMotion` (`@/components/redesign/motion`).

- [ ] **Step 1: Write the failing test**

```ts
it("renders two radios with the active one checked and only it in the tab order", ...)
  // role="radiogroup" named "Environment"; Staging/staging.lemelyig.com, Production/lemelyig.com
it("has no select element and no Binny import in either source file", ...)
it("renders the bar's message in production and makes it inert in staging", ...)
  // "You are editing production. Students see every publish." + "Back to staging"
it("renders neither off the admin host nor in the school lane", ...)
it("keeps the theme out of it", () => {
  expect(css).not.toMatch(/data-theme|color-scheme|\.dark/)   // except the one --admin-danger override, asserted below
})
it("scopes every rule to the admin host", ...)   // each selector starts :root[data-admin-env or .lm-admin-
it("animates one inherited number so remounts cannot restart it", () => {
  expect(css).toMatch(/@property --admin-p \{[^}]*inherits: true/)
  expect(css).toMatch(/transition:\s*--admin-p 450ms var\(--ease-expo\)/)
})
it("the wave lasts 650ms and is skipped under reduced motion", ...)
```

- [ ] **Step 2:** Run. Expected: module not found.
- [ ] **Step 3: Implement.** Match `/tmp/opencode/admin-mock/index.html` lines 52-92, 110-124, 466-475, 545-548, 876-897.
  - CSS: `@property --admin-p` (number, inherits) transitions on `:root[data-admin-env]`; production sets 1. `--admin-thumb` likewise with `--ease-spring`. The thumb's `translateY`, the tint (`calc(var(--admin-p) * 6%)`), the main inset ring (3 px) and the bar's `max-height` (`calc(var(--admin-p) * 320px)`, `overflow: hidden`) all read it. The tree remounts on a switch, so per-element transitions would not run.
  - Colour: `--admin-danger: var(--md-error)`; in dark `oklch(0.52 0.19 25)` (the mock's value; `--md-error` is a light ink there). This is the only dark override. White on it must measure ≥ 4.5:1 in a test using `oklchToSrgb`.
  - Click: one `div` appended to `document.body`, radial gradient centred on the pressed option, WAAPI scale 0→1 and opacity 1→0, 650 ms, removed on finish; content fades out 110 ms (`fadeOut`) and in 260 ms.
  - Reduced motion: no wave, no fades, no ping; the global rule already shortens the transitions.
  - After a switch the remounted switch focuses its checked radio (module flag consumed on mount). Below `sidebar` the console's switch is in the drawer, which closes, so focus goes to `main` and the page and danger bar are in view. `"busy"` shows the existing toast: "Wait for the current save to finish, then switch."
  - Health line: `useQuery(["admin","health",env])` timing `request("/health")`, 60 s interval, "API 41 ms" or "API unavailable".
  - Switch sits above the nav in both the aside and the drawer (`useId`, not fixed ids); env pill in `AdminTopBar` below `sidebar`.
- [ ] **Step 4:** Run `adminEnvUi adminRoutes hallmarkStamp contrastRules design-tokens rtlSafety`, `npx oxlint`, `npx tsc -b`. Expected: pass.
- [ ] **Step 5: Commit** `feat(web): add the environment switch and production danger bar`

### Task 13: Docs, visual check, full gate

**Files:** Modify `docs/deployment.md` (new "Admin console" section holding the user-only steps below), `docs/ci-cd.md` (variable table, `deploy-admin`).

- [ ] **Step 1:** Write the docs.
- [ ] **Step 2:** Run the dev server and drive `http://admin.localhost:5173` with Playwright, network mocked per environment, at 1440, 1024 and 390, light and dark, for: staging, mid-switch (about 300 ms), production, production sign-in. Compare with `/tmp/opencode/admin-mock/v7-01-staging.png`, `v7-03-prod.png`, `v7-14-dark-staging.png`, `v7-16-dark-prod.png`, `v7-19-*`. Assert in the script: keyboard-only switching, focus on the checked radio afterwards (`main` for the 390 console), axe clean, theme unchanged by a switch, no horizontal overflow at 390, no service worker registered, and with reduced motion no wave element.
- [ ] **Step 3: Full gate.** `npx tsc -b && npx oxlint && npx vitest run && npm run build && npm run check:bundle && npm run check:native`; `… -m pytest --no-cov`; `ruff check . && ruff format --check .`; `mypy lemely` if CI runs it. Expected: all pass, bundle budget unchanged.
- [ ] **Step 4:** `graphify update .`, then request an important security review of the whole branch (scope: auth, session isolation, proxy, deploy wiring).
- [ ] **Step 5: Commit** `docs: document the admin console environments`

---

## User-only steps

Do these in order; step 2 must be finished before step 5. The deploy refuses to run without its two variables.

1. **JWT secrets.** GitHub → Settings → Environments → `staging` and `production`: confirm `SUPABASE_JWT_SECRET` is set in each, at least 32 characters, and **different** in the two. After this PR a missing or default value makes that deploy fail (the old revision keeps serving).
2. **Cloudflare Access.** Zero Trust → Access → Applications → Add → Self-hosted. Name `Lemely admin`; domain `admin.lemelyig.com`, path empty; session 8 hours; HttpOnly cookie on. One policy: Action **Allow**, Include **Emails** = the named admins, Require **MFA** if your login method supports it. No Bypass or "Everyone" policy. Then copy two values into GitHub → Settings → Secrets and variables → Actions → Variables, as **repository** variables: `CLOUDFLARE_ACCESS_TEAM_DOMAIN` = the team host (`<name>.cloudflareaccess.com`, no `https://`) and `ADMIN_ACCESS_AUD` = the application's Audience (AUD) tag (64 characters). Recreating the Access application changes the tag: update the variable and redeploy.
3. **DNS.** Nothing to create: the Worker custom domain adds the record. Check that `admin.lemelyig.com` has no existing record (Cloudflare → lemelyig.com → DNS) or the first deploy fails.
4. **API token.** Confirm the `CLOUDFLARE_API_TOKEN` scope covers the Worker and route and has account-level **Access: Apps and Policies Read**. The workflow verifies the audience against the configured Access application before deploying. Confirm the production GCP deploy identity can describe both Cloud Run services.
5. **Turn it on.** Only after step 2: a new **repository** variable `ADMIN_CONSOLE_ENABLED` = `true` (an environment variable does not work; the job's `if` is read before the environment's variables exist). No new secrets. Then run the production deploy.
6. **Check.** In a private window, `https://admin.lemelyig.com` must show the Cloudflare Access login.
7. **Admin accounts (each environment, once).** At least 5 minutes after this PR's deploy serves 100% of traffic: sign up a new student or teacher account with an allowed address, no phone, and verify the email (don't onboard or use it). Then GitHub → Actions → "Grant platform admin" → Run workflow (from `main` for production): pick the environment, enter the email, run once with `dry_run` on, then again with it off and the reported user id in `expected_user_id`. Then use "Forgot password" to sign in. Full steps: `docs/deployment.md` §3.6.

## Open risks

- The public Workers still forward `/api/internal/*`: Cloud Scheduler uses that path today, guarded by per-route cron secrets. PR 4 moves Scheduler first, then blocks it.
- The admin SPA ships from `main`, while staging runs `develop`; a breaking API change on develop could break the staging side of the console until promotion.
- When the Access session expires, XHRs are redirected cross-origin and blocked by the CSP, so screens look offline until a reload.
- If both environments shared one JWT secret, tokens would cross. The code cannot see both; step 1 is the control.
- GoTrue errors other than a bad password (429, 5xx) also report `wrong_password`. It fails closed.
