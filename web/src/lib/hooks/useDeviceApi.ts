import {
  useMutation,
  useQuery,
  useQueryClient,
  type UseMutationResult,
  type UseQueryResult,
} from "@tanstack/react-query"
import { activeEnv } from "@/lib/adminEnv"
import { ApiError, request } from "@/lib/api"
import { endSessionsFrom, getSession, signInsNow, type SignIns } from "@/lib/auth/storage"
import type { DeviceList, DeviceRevoked } from "@/lib/deviceTypes"

/*
 * React-query hooks over `/api/me/devices` (G-11). Follows useMeApi.ts's
 * conventions: one hook per endpoint and no `fallback` passed to `request()` —
 * a failure to read the device list must surface as an error the screen can
 * render, never as a silently empty list. An empty devices list is a claim
 * ("nothing is signed in") that would be false and alarming.
 */

const DEVICES_KEY = ["me", "devices"] as const

export function useDevices(): UseQueryResult<DeviceList, Error> {
  return useQuery({
    queryKey: DEVICES_KEY,
    queryFn: () => request<DeviceList>("/me/devices"),
  })
}

interface RevokeStarted {
  signIns: SignIns
  env: ReturnType<typeof activeEnv>
  /** Whether the device being signed out is the one this page runs on, per the list on screen. */
  thisDevice: boolean
}

/**
 * Sign a device out. Signing out the device in use signs this browser out: on
 * the admin host from both environments, as any deliberate sign-out does.
 *
 * That happens here, in the mutation's own callbacks, not the screen's: those
 * are dropped when the screen unmounts, and ending a session remounts it. Nor is
 * the list refetched first, since this device's token is dead and its 401 would
 * end only one environment, and as an expiry. Accounts signed in after the
 * request began are left alone (`endSessionsFrom`). Ending the session never
 * deletes queued papers; only the confirmed sign-out the screen wraps this in
 * (`deliberateSignOut`) may, and it removes the student's own once this resolves.
 *
 * When the answer is lost, or the server refused this device's token (its
 * session then ends in `api.ts`), the sign-out may well have happened, so this
 * browser signs out too rather than keep the other environment signed in. A
 * definite refusal leaves everything as it was.
 */
export function useRevokeDevice(): UseMutationResult<
  DeviceRevoked,
  Error,
  string,
  RevokeStarted
> {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (deviceId: string) =>
      request<DeviceRevoked>(`/me/devices/${deviceId}`, { method: "DELETE" }),
    onMutate: (deviceId) => ({
      signIns: signInsNow(),
      env: activeEnv(),
      thisDevice:
        queryClient.getQueryData<DeviceList>(DEVICES_KEY)?.devices.some(
          (device) => device.deviceId === deviceId && device.isCurrent,
        ) ?? false,
    }),
    onSuccess: (result, _deviceId, started) =>
      result.wasCurrent
        ? endSessionsFrom(started.signIns)
        : queryClient.invalidateQueries({ queryKey: DEVICES_KEY }),
    onError: (error, _deviceId, started) => {
      if (!started?.thisDevice) return
      const lost = !(error instanceof ApiError) || error.status === 0
      if (lost || getSession(started.env) === null) return endSessionsFrom(started.signIns)
    },
  })
}
