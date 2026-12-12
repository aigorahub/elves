# The driver verified each change on the repair branch.

Base commit a5b17da611f4518595164e0781c4bbcc14f770eb. Each batch has two independent code reviews. The local worker ran tests in temporary copies. The driver checked the committed results and CI.

## Batch 1. One session update preserves the other writers' changes.

**Validate for B1:** Workspace guard, session and landing tests cover concurrent writes, interrupted replacement, duplicate keys and the macOS path alias. See 905b1362cba3c0202433e605d65c7ab9ec25b8b6 and the 89 focused tests on the review commit.

Both reviewers passed 810ecbaee1dd84c354c6e95f05063efbe7db5f31. Close commit 8a549ef4c864c572bd68dd41bad469b4b3c1b652.

## Batch 2. A clean reviewed commit can reach readiness.

**Validate for B2:** Landing, authority and team tests cover separate receipts, exact path and digest checks, stale reviews, missing proof and unavailable stores. See 0657e1663fcae32347577119214903ebe104c126 and the 89 focused tests on the review commit.

Both reviewers passed 810ecbaee1dd84c354c6e95f05063efbe7db5f31. Close commit 3bc517e05604352d51d746ebbf599aff6be89738.

## Batch 3. Each decision uses the complete plan and the correct pull request head.

**Validate for B3:** Acceptance, landing profile, merge evidence and supervisor tests cover multiple sections, host authority, replay and mixed PR heads. See 90 checks at 3b2cab072031edba5aa403ac76938ed560d99c3a and the monitor tests on the review commit.

Both reviewers passed 8dda69b80bf3582838c4d875bc977d11cd9d3068. Close commit 835763d470e7ee5ab582a4af2f4f896c8255db8a.

## Batch 4. The monitor reports the same state after a restart.

**Validate for B4:** The focused supervisor, follow and confidence checks cover heartbeat age, remote reads, pending checkpoints, failure persistence and confidence identity. The host recorded 59 passes on the review commit.

Both reviewers passed 8dda69b80bf3582838c4d875bc977d11cd9d3068. Close commit 7a8d72c898b100325d80835ed6c35bb615e6bd38.

## Batch 5. Reconstruction preserves the evidence for each criterion.

**Validate for B5:** Supervisor and reconstruction checks cover invalid evidence, missing identities, partial final records, replay and per-row host proof. The host recorded 59 passes on the review commit. See also d964d83186449f299c37d36e563d090e6b04e701 for the follow-up validation.

Both reviewers passed 8dda69b80bf3582838c4d875bc977d11cd9d3068. Close commit beffaf43e6865f3c2057897d1ea4f122af24768a.

## Batch 6. An interrupted attempt can resume exactly once.

**Validate for B6:** The host observed 16 passes and one Linux-only skip on this commit. The supervisor tests cover exit precedence, orphan journals, retry after archive moves, unchanged proof and scope changes. Regression failures at caefac9984b111b6ee4310383719d0f0dc4a04f9 and efa6d735da5f271c6c15ee602dae20df06c4690d are resolved.

Both reviewers passed 637f3ec7db72d61bfd6da6595d84767f39632c3b. Close commit b9ca4ac10a395d3f865b1467f4579853cee9e038.

## Batch 7. The watchdog can inspect recovery without changing the run.

**Validate for B7:** The continuity, installation and supervisor checks passed at 97241e5dfaf6aea2cad499840820e61c08b98a81. The follow-up checks at c9414428740d6f3c267e25c20b8836c0d07831fe include the watchdog tests. Both reviewers cleared the recovery paths.

Both reviewers passed 041c7f3b4cc8eb95072d60542d51295d0472f212. Close commit 96ff165fde32e542539d61e72ea761b1b1da6dc3.

## Batch 8. Native workers publish a final result after startup and stop failures.

**Validate for B8:** 154 focused tests passed at c9414428740d6f3c267e25c20b8836c0d07831fe. These cover terminal records, prewalk startup, output backpressure, retained recovery evidence and checkout identity.

Both reviewers passed 041c7f3b4cc8eb95072d60542d51295d0472f212. Close commit 77e41d8104904d39a1479f3c3266c9080ef1cdf5.

## Batch 9. Routing distinguishes recovery, confidence and failure.

**Validate for B9:** 143 tests passed at the review revision. They cover routing proof, monitor and await, installed calls, confidence, retry scope and a terminal provider error with process exit 0.

Both reviewers passed 041c7f3b4cc8eb95072d60542d51295d0472f212. Close commit 4bde27f6273db9f056b3a1ec35d18a445b0bd80e.

## Batch 10. Provider cancellation preserves the last known result.

**Validate for B10:** The catalog tests cover #327 at b196345fcec0763e4beece5f0c72a9055ee74f3b. Five Devin cases passed at 660dd7c7f1e8efea85006b8105da831642521b5a. 28 tests passed at 3fb918c27254e5e054af60a8e01597477516ecae for the output and process boundary. A double fork and blocked delivery failed before the fix.

Both reviewers passed 6f31b97fee039f0c7ec7ffd5dca76871b5e9524a. Close commit 24e7a5390558273b9463eaa4e3c6a227a1e81caf.

## Batch 11. One Manus task keeps its identity until the result is known.

**Validate for B11:** All 12 recovery cases passed. They cover file aliases, waiting items, stopped claims, ID mismatches, retry after unknown creation successful fallback reuse and changed evidence after a running poll.

Both reviewers passed 6f31b97fee039f0c7ec7ffd5dca76871b5e9524a. Close commit 5d56a2474efd51b11cda9495c8bd8caf1d4a393c.

## Batch 12. Worker lease retries preserve a valid handoff.

**Validate for B12:** 86 tests passed. The fixtures cover a second checkout, repeated observations, missing samples, typed evidence, export reservations, interrupted cleanup and import recovery.

Both reviewers passed 88baef6ffa2f183c7192ac29091a0c80546fd686. Close commit 81b1d98de35020250bfdf8c40f5a4d8a5ef0309e.

## Batch 13. Driver decisions survive lost receipts and interrupted integration.

**Validate for B13:** 93 checks passed at 5c4a519f1bcf7fb3f1e7cd97bfb8cd6831ad8460. They cover interrupted Git dispatch, inbox and outbox retries, contributor records and the local mailbox. 18 tests at 83bb62b5d92c54dbbc245e78f6e65fa1e8f11d35 cover the lost receive reply. The live Lantern test was excluded.

Both reviewers passed b23f147659d502e6f3243cb1e219554b27e22c0c. Close commit 40109294a3fc2e96d5124fb309a0121435ae10ff.

## Batch 14. Cleanup preserves active checkouts and ignored evidence.

**Validate for B14:** 55 tests passed at 1fa3d04cfb9f9f1cc44211772a26fbfbb038c745 with temporary repositories and file remotes. They include hidden and ignored edits, exact registration, owner release, relative Git paths, grafts, changed branches and offline peers.

Both reviewers passed b23f147659d502e6f3243cb1e219554b27e22c0c. Close commit c4dd5203032023505f18ee1caba7f8e9b37baa93.

## Batch 15. Learning edits remain reversible after interruption.

**Validate for B15:** 48 tests passed at the review head. They include interrupted history, repeated rollback, different documents with the same stem, fenced examples, digest restoration and API inspection.

Both reviewers passed b23f147659d502e6f3243cb1e219554b27e22c0c. Close commit e928f5bd98a05d069f44adb582ddb606bb637030.

## Batch 16. Runtime rules reflect actual external and resource limits.

**Validate for B16:** The 168 tests at 8122f3ee41744c346cb92aab28dbadbcadd2949f and 85 at 4cfb83e6e2b1e4639a7132c7c1a9899ca7e24acf cover #314 and #315. Another 20 passed at 11588794c2276409947230bb8f186bf4c238ea62. They include retry receipts, long branch names, exact event budgets and isolated checkout creation.

Both reviewers passed 3add5767c1133aeacf53acac7aa8739b4bfddccf. Close commit 2e558f0cdf4f6e2fc8f29a17e043cf0d7881913e.

## Batch 17. Verification runs the tests that the plan selects.

**Validate for B17:** 355 tests passed at 225087db64325a70f8c60ccd80f92556a31b7c30. Another 139 and the consistency check passed at the review commit. Fixtures cover late failing modules, broad discovery, missing bases, wrapped commands, positional order, recovery and concurrent gates.

Both reviewers passed 3add5767c1133aeacf53acac7aa8739b4bfddccf. Close commit cbbe1bb97a6a3fa6cb27d1eb677eccb2d1460d3f.

## Batch 18. The installed skill and source checkout agree on the repaired workflows.

**Validate for B18:** At af5db225cf1a2ee6635ee5e8bbd85642f7f69909, 215 focused tests and 52 issue checks passed. Four installed hosts resolved the helpers and parsed 15 commands. The upgrade retained configuration and packet files. The strict reader rejected unrelated history for #326. The branch includes #327 once. After the guide corrections, 159 tests passed at 99f360cd3689cec6f5c876d3cd9bbb954636c8ec. Another 110 and the consistency check passed at this revision. Native Grok cannot use single-phase retry.

Both reviewers passed 6996557d726023aedf62c8d9cf896cdacd3c9ec3. Close commit f8c0b67b5dafd431eee30a8856cd1c88a3082a7e.

## The final review found nine more cases.

At 0da6196bb2a686f7ac22fe81eb795d6a227c847a, 282 tests passed. They include case variants of one session file (B1), independent review without a saved checkout path (B2 and B13), two pull requests at one commit (B2 and B3), a stale default branch (B14 and B16) and a repeated rollback after a later edit (B15). Use a distinct run ID for each rollback.

At c4ed60ed4b76ff4e1dcfdd7979f6456ff268c2b2, 183 tests passed. They include a checkpoint before a clean exit without a report (B3 and B5), a refused handoff and a missing driver key during a pending retry (B6 and B7), and the space for both Devin discovery events (B16). The release gate rejected two old API exceptions. The API comparison against the audit base passed with no exceptions for 2.47.0 (B18).
