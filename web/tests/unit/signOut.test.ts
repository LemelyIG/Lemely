import { beforeEach, describe, expect, it, vi } from "vitest"
import { deliberateSignOut } from "@/lib/auth/signOut"
import {
  enqueueUpload,
  listQueuedUploads,
  removeUnsentUploads,
  type QueuedUpload,
  type UploadQueueAdapter,
} from "@/lib/offline/uploadQueue"

/*
 * A deliberate sign-out is the only session end that may delete a queued
 * paper, and only after the student has agreed to it. Driven here against the
 * real queue functions over an in-memory store, with the prompt and the
 * session end injected.
 */
function memoryStore(): UploadQueueAdapter {
  const backing = new Map<string, unknown>()
  return {
    get: async <T>(key: string) => backing.get(key) as T | undefined,
    set: async <T>(key: string, value: T) => {
      backing.set(key, value)
    },
    del: async (key: string) => {
      backing.delete(key)
    },
    keys: async () => [...backing.keys()],
  }
}

const paper = (id: string, ownerId: string): Omit<QueuedUpload, "attempts" | "status"> & { ownerId: string } => ({
  id,
  ownerId,
  idempotencyKey: `key-${id}`,
  scan: new Blob(["scan"]),
  scanName: "scan.pdf",
  markScheme: null,
  createdAt: Date.now(),
})

describe("deliberateSignOut", () => {
  let store: UploadQueueAdapter
  let owner: string | undefined
  const end = vi.fn(async () => {
    owner = undefined
  })

  const ids = async () => (await listQueuedUploads(store)).map((entry) => entry.id).sort()
  const unsentIdsOf = async (ownerId: string) =>
    (await listQueuedUploads(store)).filter((entry) => entry.ownerId === ownerId).map((entry) => entry.id)
  const run = (confirm: (count: number) => Promise<boolean>, beforeEnd?: () => Promise<void>) =>
    deliberateSignOut({
      currentOwner: () => owner,
      unsentIds: unsentIdsOf,
      confirm,
      beforeEnd,
      removePapers: (ownerId, counted) => removeUnsentUploads(ownerId, counted, store),
      end,
    })

  beforeEach(async () => {
    store = memoryStore()
    owner = "a"
    end.mockClear()
    await enqueueUpload(paper("a-waiting", "a"), store)
    // Failed: at the attempt cap. Still an unsent paper the student would lose.
    await store.set("lemely-upload:a-failed", { ...paper("a-failed", "a"), attempts: 5, status: "queued" })
    await enqueueUpload(paper("b-waiting", "b"), store)
    await store.set("lemely-upload:legacy", { ...paper("legacy", "x"), ownerId: undefined, attempts: 0, status: "queued" })
  })

  it("asks first, counting this student's waiting and failed papers only", async () => {
    const confirm = vi.fn(async () => false)
    await run(confirm)
    expect(confirm).toHaveBeenCalledExactlyOnceWith(2)
  })

  it("Keep: nothing is removed, nothing is revoked, and the student stays signed in", async () => {
    const beforeEnd = vi.fn(async () => {})
    expect(await run(async () => false, beforeEnd)).toBe(false)
    expect(beforeEnd).not.toHaveBeenCalled()
    expect(end).not.toHaveBeenCalled()
    expect(await ids()).toEqual(["a-failed", "a-waiting", "b-waiting", "legacy"])
  })

  it("Sign out anyway: removes only this student's papers, then ends the session", async () => {
    expect(await run(async () => true)).toBe(true)
    expect(end).toHaveBeenCalledTimes(1)
    expect(await ids()).toEqual(["b-waiting", "legacy"])
  })

  it("removes only the papers it counted: one queued from another tab while the question was open survives", async () => {
    const confirm = vi.fn(async () => {
      await enqueueUpload(paper("a-late", "a"), store)
      return true
    })
    expect(await run(confirm)).toBe(true)
    expect(confirm).toHaveBeenCalledExactlyOnceWith(2)
    expect(await ids()).toEqual(["a-late", "b-waiting", "legacy"])
  })

  it("does not ask a student with no unsent papers, even when others have some", async () => {
    owner = "c"
    const confirm = vi.fn(async () => true)
    expect(await run(confirm)).toBe(true)
    expect(confirm).not.toHaveBeenCalled()
    expect(end).toHaveBeenCalledTimes(1)
    expect(await ids()).toEqual(["a-failed", "a-waiting", "b-waiting", "legacy"])
  })

  it("removes nothing when the account changed while the question was open", async () => {
    const confirm = async () => {
      owner = "b"
      return true
    }
    expect(await run(confirm)).toBe(false)
    expect(end).not.toHaveBeenCalled()
    expect(await ids()).toEqual(["a-failed", "a-waiting", "b-waiting", "legacy"])
  })

  it("removes the confirmed papers and resolves true when the work before the sign-out already ended the session", async () => {
    // Revoking this device ends the session itself (`useRevokeDevice`) before this resolves.
    const beforeEnd = async () => {
      owner = undefined
    }
    expect(await run(async () => true, beforeEnd)).toBe(true)
    expect(await ids()).toEqual(["b-waiting", "legacy"])
    // Nothing left to end: the session is already gone.
    expect(end).not.toHaveBeenCalled()
  })

  it("stops, removing nothing, when a different account signed in during the work before the sign-out", async () => {
    const beforeEnd = async () => {
      owner = "b"
    }
    expect(await run(async () => true, beforeEnd)).toBe(false)
    expect(end).not.toHaveBeenCalled()
    expect(await ids()).toEqual(["a-failed", "a-waiting", "b-waiting", "legacy"])
  })

  it("stops without ending the session when a different account signed in while the papers were being removed", async () => {
    const signedOut = await deliberateSignOut({
      currentOwner: () => owner,
      unsentIds: unsentIdsOf,
      confirm: async () => true,
      removePapers: async (ownerId, counted) => {
        await removeUnsentUploads(ownerId, counted, store)
        // Another tab signs in as B while A's papers are being deleted.
        owner = "b"
      },
      end,
    })
    expect(signedOut).toBe(false)
    expect(end).not.toHaveBeenCalled()
    // Only A's papers went: B's, and the paper with no owner, are untouched.
    expect(await ids()).toEqual(["b-waiting", "legacy"])
  })

  it("keeps the papers and the session when the work before the sign-out fails", async () => {
    const beforeEnd = async () => {
      throw new Error("revoke failed")
    }
    await expect(run(async () => true, beforeEnd)).rejects.toThrow("revoke failed")
    expect(end).not.toHaveBeenCalled()
    expect(await ids()).toEqual(["a-failed", "a-waiting", "b-waiting", "legacy"])
  })

  it("still signs out, deleting nothing, when the queue cannot be read", async () => {
    const confirm = vi.fn(async () => true)
    const signedOut = await deliberateSignOut({
      currentOwner: () => owner,
      unsentIds: async () => {
        throw new Error("idb down")
      },
      confirm,
      removePapers: (ownerId, counted) => removeUnsentUploads(ownerId, counted, store),
      end,
    })
    expect(signedOut).toBe(true)
    expect(confirm).not.toHaveBeenCalled()
    expect(await ids()).toEqual(["a-failed", "a-waiting", "b-waiting", "legacy"])
  })
})
