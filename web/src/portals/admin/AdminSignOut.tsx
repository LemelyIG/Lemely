/* Hallmark · pre-emit critique: P4 H4 E4 S5 R4 V4 */
import { useNavigate } from "react-router-dom"
import { SignOut } from "@phosphor-icons/react"
import { Button } from "@/components/ui/button"
import { isAdminHost } from "@/lib/adminEnv"
import { useAuth } from "@/lib/auth/AuthContext"

/**
 * Sign out of this browser. Local, so it works with the API down. On the admin
 * host it ends every environment's session and the guard then signs in inline,
 * so it names no environment and goes nowhere; elsewhere it lands on /login.
 */
export function AdminSignOut() {
  const { logout } = useAuth()
  const navigate = useNavigate()
  const signOut = () => {
    // Session caches finish clearing before the sign-in screen mounts.
    void logout().then((signedOut) => {
      if (signedOut && !isAdminHost()) navigate("/login", { replace: true })
    })
  }
  return (
    <Button
      type="button"
      variant="ghost"
      size="sm"
      icon={<SignOut size={16} aria-hidden="true" />}
      onClick={signOut}
      className="-ms-2 self-start px-2.5"
    >
      Sign out
    </Button>
  )
}
