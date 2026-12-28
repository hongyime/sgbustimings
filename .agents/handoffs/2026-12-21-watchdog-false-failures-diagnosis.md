# Diagnosis - watchdog false failures (2026-12-21)

## Symptom

`.github/workflows/watchdog.yml` fails whenever `latest_snapshot` is older than
an inline 75-minute threshold (`watchdog.yml:64-68`). Measured over its first 24
runs (2026-12-16 .. 2026-12-20): **17 failures, 7 successes**. One retrievable
failed log shows `age=89.9 min` -> FAIL: 89.9 min is a completely ordinary gap,
well below the median gap (132.6 min), so this is a false failure.

## Actual history (from GitHub run history, 2026-12-14 .. 2026-12-20)

Gaps between successful `collect.yml` runs (n=57 gaps), i.e. the age of
`latest_snapshot` between refreshes:

| n | min | p50 | p90 | p95 | p99 | max |
|---|-----|-----|-----|-----|-----|-----|
| 57 | 0.5 | 132.6 | 373.2 | 441.3 | 648.2 | 686.8 |

Supporting evidence from the same window:
- Scheduled-only collect runs (n=22 gaps): p50 366.0, p90 902.7, p95 1034.9,
  p99 1067.4, **max 1074.6 min (17.9 h)**. The successful-run gaps are shorter
  partly because the watchdog's own failsafe dispatches collect; without them,
  GitHub cron drops enough slots to leave ~18 h holes.
- Watchdog run gaps (n=23): p90 411.4, max 678.0 min - the watchdog itself is
  dropped for hours, so no check happens at all in those windows.
- The 75 min threshold sits far below p50: more than half of all normal checks
  must fail. It is not a stale-data alarm, it is a jitter alarm.

## Root cause

A single threshold is doing two different jobs: "data is not as fresh as we
want" (self-heal trigger) and "something is genuinely broken" (alarm). Expected
cron jitter trips the alarm, and the recovery dispatch is coupled to the
failure, so every jitter episode is a red run.

## Hard-limit derivation

The hard limit must not trip on jitter that history justifies. The observed
tail is undersampled (p99 ~= max with only 57 gaps), so the worst observed
no-recovery gap is the honest lower bound for "normal" jitter: 1074.6 min.
Two independent estimates:

1. Worst observed no-recovery gap + ~10% headroom: 1074.6 x 1.1 = 1182.1.
2. p99 + (p99 - p50) = 648.2 + 515.6 = 1163.8.

Both round up to the next full hour: **HARD_LIMIT_MIN = 1200 (20 h)**. It is
~75% above the observed successful-gap max (686.8) and ~12% above the worst
scheduled gap. A smaller round number such as 720 (12 h) would sit only 33 min
above the observed max - a false failure waiting for the next slightly worse
gap.

The 75-minute value is kept as the **recovery trigger** (desired freshness),
not as a failure condition.

## Fixed logic

| age of latest_snapshot | recovery dispatch | watchdog result |
|---|---|---|
| <= 75 min | none | pass |
| 75 < age <= 1200 min | dispatch collect once | pass if dispatch succeeds, fail if it fails |
| > 1200 min | dispatch collect once | **fail** (genuinely stale) even if dispatch succeeds |
| unknown (no snapshot) | dispatch collect once | fail |

Only two things fail the run: age beyond the justified hard limit, or a failed
recovery dispatch.

## Tests to add (`tests/test_watchdog.py`)

1. normal (30 min): no dispatch, no failure
2. ~90 min jitter: dispatch attempted once, succeeds -> no failure
3. genuinely stale (1201 min): fails
4. recovery success (800 min, dispatch ok): no failure
5. recovery failure (90 min, dispatch error): fails

## Verification (2026-12-21)

- `gh run list -R hongyime/sgbustimings -w collect.yml --limit 1000` reproduced every
  figure above: 63 runs (58 success, 2 cancelled, 3 still running), 57 success gaps with
  p50 132.6, p90 373.2, p95 441.3, p99 648.2, max 686.8 min; scheduled-only 22 gaps with
  p50 366.0, p90 902.7, p95 1034.9, p99 1067.4, max 1074.6 min; watchdog 24 runs
  (17 failure / 7 success) and 23 watchdog gaps with p90 411.4, max 678.0 min.
- Failed watchdog run 50508183059 log, verbatim:
  `- latest_snapshot=2026-12-19T14:30:28.921720+00:00 age=89.9 min (threshold 75 min)`.
- Implementation: the inline heredoc in `.github/workflows/watchdog.yml` is now
  `python3 scripts/watchdog.py` (`RECOVER_AFTER_MIN = 75`, `HARD_LIMIT_MIN = 1200`).
  The hourly_stats deadline check and the 350 MB DB-size check are unchanged.
- Tests: `python3 -m unittest tests.test_watchdog -v` -> 6/6 OK (normal, 90 min jitter,
  exactly at the hard limit, hard stale, recovery success, recovery failure). Full suite
  in a fresh venv with the pinned requirements: 91 tests OK, 3 expected PG skips.
- YAML: `yaml.safe_load` OK; the watchdog job keeps `actions: write`, `GH_TOKEN` and
  `DATABASE_URL`; `git diff --check` clean.
- Not done: no commit or push - production (deployed site and `main`) is untouched.
