/*
 * The only paths the admin host serves. The build is shared with the public
 * site, whose other pages have no admin gate and no environment warning.
 */
const SETTINGS = new Set(["/settings/devices", "/settings/notifications", "/settings/profile", "/settings/install"])

export function isAdminPath(pathname: string): boolean {
  const path = pathname.replace(/\/+$/, "")
  return path === "/platform" || path.startsWith("/platform/") || SETTINGS.has(path)
}
