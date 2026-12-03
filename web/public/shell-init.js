/*
 * A6/A7 review fix (CSP HIGH 1). External so CSP's `script-src 'self'` (no
 * `unsafe-inline`, no nonce, no hash) permits it without weakening the
 * policy — see `index.html`'s own comment for the full story. Runs as an
 * early, parser-blocking `<script src>` (no defer/async), the same
 * synchronous-at-this-point-in-the-parse timing the inline version it
 * replaces had, so `data-shell` is still set before the shell markup below
 * it paints.
 */
;(function () {
  // `admin.localhost` is the dev server only.
  function isAdminHost() {
    return location.hostname === "admin.lemelyig.com" || location.hostname === "admin.localhost"
  }

  // Platform for the native phone frame (docs/superpowers/plans/
  // 2026-11-08-native-mobile-frame.md). This is the ONLY platform resolver:
  // src/lib/platform.ts's readPlatform just reads data-platform back.
  // tests/unit/platform.test.ts runs this file against the decision table.
  try {
    var nav = window.navigator || navigator
    var ua = (nav && nav.userAgent) || ""
    var uaData = nav && nav.userAgentData
    var platform = "other"
    if (uaData && uaData.platform === "Android") platform = "android"
    else if (/\b(iPhone|iPad|iPod)\b/.test(ua)) platform = "ios"
    else if (/\bMacintosh\b/.test(ua) && nav.maxTouchPoints > 1) platform = "ios"
    else if (/\bAndroid\b/.test(ua)) platform = "android"
    document.documentElement.dataset.platform = platform
  } catch (platformError) {
    // Worst case the page keeps design A (no data-platform = "other").
  }

  // Theme preference (C5b). Resolves and paints the theme BEFORE the shell
  // markup below is parsed, so a cold load in dark mode never flashes light
  // first — the same "runs early, parser-blocking, no defer/async" timing
  // the `data-shell` setter below relies on. Wrapped in its own try/catch,
  // separate from the click-handler block below: `localStorage` throws in
  // some contexts (private browsing, storage disabled by policy), and a
  // theme-resolution failure here must never stop `data-shell` from being
  // set afterwards.
  try {
    var storedTheme = null
    try {
      storedTheme = localStorage.getItem("lemely.theme")
    } catch (storageError) {
      storedTheme = null
    }
    var prefersDark = false
    try {
      prefersDark = !!(window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches)
    } catch (mediaError) {
      prefersDark = false
    }
    // Same three-way table as `src/lib/theme/theme.ts`'s `resolveTheme` —
    // this file cannot import that module (it runs before any bundle
    // exists), so the table is duplicated here in plain ES5;
    // `tests/unit/themeInit.test.ts` pins the two against each other.
    // The one rule (`resolveEffectiveTheme` in theme.ts): signed in ? preference : light.
    // "Signed in" is whatever `lib/auth/storage.ts` persists synchronously: a parseable
    // `lemely.session` object, or on the admin host one per environment and not that one
    // (`hasAnySession`). No stored session means light, never OS dark.
    var signedIn = false
    var sessionKeys = isAdminHost()
      ? ["lemely.session.staging", "lemely.session.production"]
      : ["lemely.session"]
    for (var i = 0; i < sessionKeys.length && !signedIn; i++) {
      try {
        var storedSession = localStorage.getItem(sessionKeys[i])
        signedIn = !!storedSession && JSON.parse(storedSession) !== null
      } catch (sessionError) {
        signedIn = false
      }
    }
    var resolvedTheme
    if (!signedIn) {
      resolvedTheme = "light"
    } else if (storedTheme === "light") {
      resolvedTheme = "light"
    } else if (storedTheme === "dark") {
      resolvedTheme = "dark"
    } else {
      resolvedTheme = prefersDark ? "dark" : "light"
    }
    document.documentElement.dataset.theme = resolvedTheme
    var themeMeta = document.querySelector('meta[name="theme-color"]')
    if (themeMeta) {
      var resolvedColor =
        resolvedTheme === "dark"
          ? themeMeta.getAttribute("data-theme-dark")
          : themeMeta.getAttribute("data-theme-light")
      if (resolvedColor) {
        themeMeta.setAttribute("content", resolvedColor)
      }
    }
  } catch (themeError) {
    // Never let a theme-resolution failure block the data-shell setter
    // below — worst case the shell paints in the light ladder.
  }

  // Admin environment, so the production tint is right on the first paint.
  // Mirrors `src/lib/adminEnv.ts`: anything but "production" is staging.
  try {
    if (isAdminHost()) {
      var adminEnv = "staging"
      try {
        if (sessionStorage.getItem("lemely.admin.env") === "production") adminEnv = "production"
      } catch (adminStorageError) {
        adminEnv = "staging"
      }
      document.documentElement.dataset.adminEnv = adminEnv
    }
  } catch (adminEnvError) {
    // The app sets it again on the next switch.
  }

  // Sets `data-shell="portal"` on `#root` before the shell markup is parsed,
  // so the browser never paints the portal chrome skeleton and then has to
  // hide it again for a non-portal path. Portal prefixes read off
  // `src/routes.tsx`: `studentRoute`/`teacherRoute`/`parentRoute` mount at
  // `/student`, `/teacher`, `/parent`; the two admin lanes
  // (`schoolAdminRoute`/`platformAdminRoute`) mount at `/school` and
  // `/platform` — there is no literal `/admin` route in this router.
  if (/^\/(student|teacher|parent|school|platform)(\/|$)/.test(location.pathname)) {
    document.getElementById("root").dataset.shell = "portal"
  }

  // The tier 3 "Still loading" reload button doesn't exist in the DOM yet at
  // this point — it's far below this script tag in source order — so a
  // direct `querySelector` here would find nothing. A delegated listener on
  // `document` (which always exists) works regardless of when the button is
  // actually inserted.
  document.addEventListener("click", function (event) {
    if (event.target.closest(".lm-shell-reload")) {
      location.reload()
    }
  })
})()
