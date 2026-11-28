# Learnings: lifecycle repairs (Elves 2.46.0)

- SQLite builds differ on a hot rollback journal opened through `?mode=ro`: SQLite 3.54.1 fails with `attempt to write a readonly database`, while Apple's 3.51.0 reads through it. A regression test for that path fails before the fix only on affected builds (audit evidence, 2026-11-28).
