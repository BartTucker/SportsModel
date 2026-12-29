# Changelog

All notable changes to the CBB, NFL and NBA projection models and pick log.

## 2026-12-29

### fix: NBA and CBB projection formula
- **What changed:** `project()` in `update_nba.py` and `update_cbb.py` now uses the standard efficiency form: each team's points = pace × (team offense + opponent defense) / 2 / 100. Home court (NBA 2.8, CBB 3.2) and pace are unchanged. NFL is unchanged.
- **Old behavior:** points = pace × (offense / 100 + (1 − opponent defense / 100)). This subtracted the opponent's defense rating instead of adding it, which deflated totals and reversed how defense affected spreads.
- **Why:** the baseline audit found the NBA pick Bulls @ Hawks Under 231.5 logged with a model total of 185.7 (edge 45.8), and CBB Virginia @ Clemson Over 141.5 with a model total of 162.8 (edge 21.3). Both are far outside plausible model-vs-market gaps.
- **Before → after on the current boards (same lines):**

| Pick | Old model | Old edge | New model | New edge |
|---|---|---|---|---|
| NBA Bulls @ Hawks Under 231.5 | total 185.7 | 45.8 | total 224.8 | 6.7 |
| CBB Virginia @ Clemson Over 141.5 | total 162.8 | 21.3 | total 146.7 | 5.2 |
| CBB Clemson +10.5 | fair ~-2.2 (Clemson by 2.2) | 12.7 | fair ~+3.0 (Virginia by 3.0) | 7.5 |
| CBB Bryant +1.5 | fair ~-3.9 | 5.4 | fair ~-0.9 | 2.4 |

- **Expected effect:** realistic totals and correctly signed defensive effects on spreads. All six current picks still clear their edge cutoffs after the fix; none drop off.

### fix: pick log line, columns, and pick_id
- **What changed:** `picks_log.py` now writes the actual line taken into `line`. Added columns `event_id`, `event_start_time`, `close_line`, `close_odds`, `close_captured_at`, `home_score`, `away_score`, `result`, `clv`, `flag`, plus snapshot columns `snap_line`, `snap_odds`, `snap_captured_at`. `pick_id` is now `league|event_id|market|side` (falls back to the game name when `event_id` is unknown), so the line is no longer part of the key. A new pick is treated as already logged if the same league + market + side matches on either event_id or game name. The board scripts now pass the line, side, event_id and event_start_time through to the logger.
- **Old behavior:** `"line": r.get("edge", "")` stored the edge in the `line` column (for example 21.3 for Over 141.5). `pick_id` was `league|game|market|pick`, which included the line, so a line move logged the same game and market again as a new pick. There were no closing-line or result columns.
- **Migration of the 6 existing rows:** `line` re-parsed from the pick text (141.5, +10.5, +1.5, +7.5, 51.5, 231.5). `pick_id` rewritten without the line. `event_start_time` filled from the public ESPN schedule: Virginia @ Clemson 2026-12-29T17:00Z, Harvard @ Bryant 2026-12-29T19:00Z, Bulls @ Hawks 2026-12-30T00:00Z, Ravens @ Bengals 2027-01-01T01:15Z. `event_id` left blank because the SharpAPI event IDs were not available; the closing-line step fills it from the odds rows on the next run. `flag` = `old_formula` on the four CBB/NBA rows so they are excluded from tuning.
- **Why:** the audit found the `line` column held the edge, and CLV (the primary metric) could not be computed without the line taken and a closing line.
- **Expected effect:** the line taken is recorded correctly, line moves no longer duplicate picks, and the log has the fields needed for CLV and results.

### fix: closing-line capture and CLV
- **What changed:** new `close_lines.py`, called at the end of each board update with the odds rows that update already downloaded from the free SharpAPI `/api/v1/odds` endpoint. For each logged pick in that league whose game has not started, it fills `event_id`/`event_start_time` if missing and saves the current main line and odds at the same book the pick was logged at into `snap_*`. Once `event_start_time` passes, the last pregame snapshot is frozen into `close_line`, `close_odds`, `close_captured_at`, and `clv` is computed in points, positive meaning we beat the close: spreads and unders = line taken − close; overs = close − line taken. The workflow already commits `picks/picks.csv`, so no workflow change was needed.
- **Old behavior:** no closing lines were captured and CLV was never computed.
- **Why:** SharpAPI's closing-line endpoints are not on the free tier (`/odds/closing` needs Pro or higher; `/historical/odds/closing` is Enterprise only). The free `/odds` snapshot does include `event_id` and `event_start_time`.
- **Expected effect:** CLV becomes measurable for every logged pick. Because runs are 10 minutes apart and free-tier data is delayed about 60 seconds, the frozen close can be up to roughly 10 minutes before the start.
- **Not done:** `home_score`, `away_score` and `result` stay blank. SharpAPI `/events?status=final` lists finished games but carries no scores, and scores are only on `/gamestate`, which needs a paid add-on. TODO in `close_lines.py`.

### fix: guardrail for implausibly large edges
- **What changed:** any pick with an edge over 15 points on a total or over 10 points on a spread is held back: it is shown on the board in an amber "REVIEW" section, is not logged as a green play, and `save_picks` also refuses to log it. Applies to CBB, NFL and NBA.
- **Old behavior:** every pick above the edge cutoff was shown as a green play and logged, including the 45.8-point NBA edge and the 21.3-point CBB edge produced by the old formula.
- **Why:** edges that large are more likely a data or model error than a real edge.
- **Expected effect:** model or data errors are visible for review instead of being logged as picks. With the corrected formula, none of the six current picks trips the guardrail.
