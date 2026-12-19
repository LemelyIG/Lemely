# Worker briefs (historical)

These are the briefs that produced the verified 0610/5070 schemes in the L8 run, kept as the source of
the encoding and verification rules to reuse in new thread briefs. They were written for the owner's
machine: `<SCRATCH>` stands for that run's scratch directory and `<repo>` for a Lemely checkout. Paths,
waves and stem lists in them are that run's; take the rules, not the paths. Current tool usage is in
`../README.md`.

Two of their rules are superseded for the cloud ingestion run: no AI-read runs are made (a thread reads
the printed page and writes `l8r-overlay-1` overlays instead), and tests run only against a throwaway
`lemely_test_<thread>` database.
