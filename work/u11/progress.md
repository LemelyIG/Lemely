# U11 progress (#293, #254 web side)

- Branch u11/web-preview-retry-queue-state off origin/develop 82b808d7.
- #254: ReviewItem.tsx was deleted in 0a920cf8 (new review/ screen). The new AnswerPanel disables Next while the queue has not loaded (pos 0 of 0) and never shows "Back to queue" as an end-of-queue control. Adding a regression test, then closing with evidence.
- #293: not fixed. useScanPreview sets null on any rejection; fetchBlobResponse drops Retry-After. Plan: carry Retry-After in fetchBlobResponse, retry 503 with backoff (limit), cap concurrent preview fetches at 3. Server Retry-After (upload_utils.py) waits for U6.
- Red first: 7 new tests failed (Retry-After not carried, no retry, no concurrency cap).
- Fixed: api.ts fetchBlobResponse carries Retry-After; useScanPreview retries 503 (Retry-After or 1/2/4 s, 4 tries, 30 s cap), at most 3 previews in flight.
- #254 regression test added (reviewQueueNotLoaded.test.ts).
- Local web: typecheck, lint, check:copy, build green; vitest: only zipEntries.test.ts fails locally (Node 22 here vs 26 in CI; untouched file).
