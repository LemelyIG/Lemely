/* Hallmark · pre-emit critique: P4 H4 E4 S4 R4 V4 */
import { ConfirmModal } from "@/components/ui/confirm-modal"
import { useAuth } from "@/lib/auth/AuthContext"
import { signOutUnsentCopy } from "@/lib/scan/queueCopy"

/**
 * The question a sign-out asks a student who still has papers not sent:
 * signing out removes them. Mounted once by the root route, not by
 * `AuthProvider`, which sits above the router that `Modal` needs. Every
 * sign-out entry point reaches it through `logout()`.
 */
export function SignOutConfirm() {
  const { signOutPrompt } = useAuth()
  return (
    <ConfirmModal
      open={signOutPrompt?.open ?? false}
      {...signOutUnsentCopy(signOutPrompt?.count ?? 1)}
      // The description already says what is lost.
      consequence=""
      confirmLabel="Sign out anyway"
      cancelLabel="Keep"
      onConfirm={() => signOutPrompt?.answer(true)}
      onCancel={() => signOutPrompt?.answer(false)}
    />
  )
}
