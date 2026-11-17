# Invalid runs

Files ending in `.csv.invalid` are kept as evidence, not as data. `summarize-results.py`
globs `*.csv`, so they never reach a table.

| File | Why it is invalid |
|---|---|
| `cache-mtp2-c2048.csv.invalid` | MTP draft 2 at cache 2,048 measured before the cache was re-sized on reload; the row is `none`, not `mtp` |
| `pmin2-none.csv.invalid` | `/api/config` is a partial update: `drop-cold-experts 0.35` and `expert-substitute 0.15` were still set from `lossy-sweep`, so this "none" row read 115 MiB/token instead of 314 and 2.42 tok/s instead of 2.21 |
| `pmin2-d2p0.3.csv.invalid` | same leak: 136 MiB/token, 2.22 tok/s. Not a valid gate row |
| `pmin2-d2p0.5.csv.invalid` | same leak: 124 MiB/token, 2.41 tok/s. Not a valid gate row |
| `pmin-prose-pmin0.4.csv.invalid` | `n-expert-used=6` leaked from `lossy-sweep` (its `restore` never wrote the key back). `config_json` has no `n-expert-used`, and 50–85 MiB/token is impossible at 10 experts / cache 2,048 (floor 314). The 2.84–2.95 tok/s "gate win" belongs to 6 experts |
| `pmin-prose-pmin0.6.csv.invalid` | same `n-expert-used=6` leak. Shows the same 46–58 MiB/token signature |
| `pmin-moe-pmin0.6.csv.invalid` | same `n-expert-used=6` leak |

The clean re-run is `pmin3-*` (10 experts, every baseline key written per row:
`n-expert-used=0`, `drop-cold-experts=0`, `expert-substitute=0`, `threads-batch=6`).
That run is what the `mtp-p-min` correction in `docs/tuning.md` §3 is based on.

Two lessons, both now written into `docs/benchmarks.md` §7:

1. **Check `read_mib_per_tok` before believing a speed number.** 46–85 MiB/token at
   cache 2,048 / 10 experts is physically impossible, so the row is a different config
   no matter what its tag says.
2. **`/api/config` is a partial update.** A sweep must write *every* key it depends on,
   including the ones it does not vary, and a "restore" row must write them too.
