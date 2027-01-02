# Changelog

## 2027-01-02

### feat: upgrade tennis model with market blend, form/layoff, small-sample shrinkage, and fresher ESPN results (tennis-v1)
- **Evaluation of tennis-v0:** 21 graded unflagged picks went 6-15 (-8.64u), with de-vigged CLV 7 beat / 10 worse / 3 even / 1 missing (avg +0.16 pp; across all 42 unflagged picks with CLV: 16 beat / 19 worse / 7 even, avg -0.21 pp). Large raw edges did not beat the close (8–12 pp: 2 beat / 4 worse, -0.43 pp; 12–15 pp: 2 beat / 3 worse, +0.08 pp), and small-sample matchups (20–40 matches) had the worst CLV (-1.04 pp, 1-4, -3.43u).
- **Historical backtest (10,220 ATP/WTA 2025–2026 matches, 10,208 with market odds):**
  - Layoff penalty (45+ days inactive, -30 Elo scaling to -60 at 135+ days) + modest recent form (K=6, 42-day half-life, clamped ±100) improves Elo LogLoss from 0.61464 to 0.61438 and Brier from 0.21364 to 0.21345.
  - Market blend (`MARKET_BLEND_WEIGHT = 0.40`) cuts LogLoss from 0.61814 to 0.59669 (-0.0215) and produces 57.5% beat-close rate (+1.48 pp avg CLV) at a 4.0 pp blended edge cutoff. On our 21 graded picks, it filters out 12 losing plays (improving 6-15 / -8.64u to 4-5 / -1.01u, +0.53 pp avg CLV).
- **Changes (all switchable via constants):**
  - `build_tennis_ratings.py`: store players with ≥8 matches (`MIN_MATCHES = 8`), track `last_match` and recency-decayed `form` (`FORM_K = 6.0`, `FORM_HALF_LIFE_DAYS = 42.0`), expand ESPN lookback to 90 days with a +1 UTC day buffer for Australia/NZ and cross-scoreboard singles routing (advances `latest_match_date` to 2027-01-02).
  - `update_tennis.py` (`tennis-v1`): apply decayed form and 45+ day layoff penalty (`LAYOFF_DAYS = 45`, `LAYOFF_PENALTY = 30.0`); skip players with <8 rated matches and linearly shrink model weight for 8–19 matches (`FULL_SAMPLE_MATCHES = 20`); blend probability with no-vig market (`MARKET_BLEND_WEIGHT = 0.40`); keep 4.0 pp blended cutoff (`ML_CUTOFF`) and set tennis REVIEW limit to 12.0 pp blended (30 pp raw disagreement); show Model %, market %, blended %, and sample counts in board reasoning.
  - `picks_log.py`: add `REVIEW_LIMITS_BY_LEAGUE["tennis"] = {"Moneyline": 12.0}` and idempotent `flag_pending_tennis_v0()` migration (cutoff `2027-01-02T04:30:00Z`) flagging only ungraded, not-yet-started `tennis-v0` picks as `old_formula` while preserving CRLF.
  - Added unit tests in `tests/test_tennis.py`. No new SharpAPI requests.

## 2027-01-01

### chore: exclude pending football picks made with the old hand-entered ratings
- **Migration:** `save_picks()` in `picks_log.py` now runs `flag_pending_old_football_picks()` before deduplication. It flags unflagged, ungraded NFL and CFB picks logged before the ratings rebuild (750050d, 2027-01-01T19:53:38Z) as `bad_ratings`, only if the game has not yet started when the migration runs. This covers NFL versions before nfl-v4 and CFB versions before cfb-v3.
- **Scope:** Graded picks, started games, existing flags, current-model picks and NFL anytime TD picks are unchanged. Only the flag field changes; CRLF line endings are preserved and rerunning is safe. The rebuilt models can re-log sides they still like at current lines. Added `tests/test_football_picks_migration.py`; no new SharpAPI requests.

### feat: rebuild CFB and NFL team ratings daily from ESPN game results (cfb-v3, nfl-v4)
- **Reason:** `update_cfb.py` and `update_nfl.py` relied on stale hand-entered ratings, causing large phantom edges and review floods (for example, projecting Georgia by only 3.5 over BYU against a 17.5–18.5 market spread, and favoring Baltimore in the NFL despite this season's results).
- **Builders:** Added `build_cfb_ratings.py` (writes `cfb/ratings.json` for all 138 FBS teams from 939 completed regular-season and bowl games; pools and down-weights FCS opponents at 0.35x; modest linear recency 0.85->1.0; regression k=1.0) and `build_nfl_ratings.py` (writes `nfl/ratings.json` for all 32 teams from 241 completed regular-season games; modest linear recency 0.75->1.0; regression k=2.0). Both use iterative additive opponent adjustment with the 2.5-point home edge removed (0 on neutral sites) and store ratings on the 2x formula scale `league_avg + 2 * (rating - league_avg)` expected by the unchanged `(off + opp_def) / 2` projection formula. Both include an ESPN spread-slope calibration guard.
- **Calibration vs ESPN spreads (recent closing + upcoming):**
  - **CFB:** slope 0.199 -> **0.928**, MAE 7.01 -> **3.60 pts** (73 covered games old; 123 all-FBS games new).
  - **NFL:** slope 0.139 -> **0.886**, MAE 5.01 -> **2.39 pts** (77 games).
- **Boards and aliases:** `update_cfb.py` (`cfb-v3`) and `update_nfl.py` (`nfl-v4`) now load `cfb/ratings.json` and `nfl/ratings.json` with fallback to the previous hardcoded ratings if missing/unreadable. Added full FBS alias/mascot matching including East Carolina and Miami (OH). Formulas, home edge (2.5), injury penalties, edge cutoffs, REVIEW limits, and board layouts are unchanged. Existing pending picks are left untouched.
- **Workflow and tests:** Added daily UTC refresh steps for `build_cfb_ratings.py` and `build_nfl_ratings.py` (without `SHARPAPI_KEY`) to `.github/workflows/update.yml`, added `tests/test_football_ratings.py`, and updated version assertions in `tests/test_injuries.py`.

### fix: recognize alternate NBA and NHL team names (props-v1 unchanged)
- **Reason:** The odds feed calls ESPN's LA Clippers "Los Angeles Clippers". NBA props skipped Clippers players, and projections for their opponents omitted the Clippers' pace and defense. Other alternate names, such as "PHO Suns", also prevented the opponent adjustment. Grading skipped the New York Rangers because the grader matched ESPN's city name "New York" to the Islanders.
- **Fix:** Normalize known NBA sportsbook aliases to ESPN team names for props projections. Grading prefers exact full team names, recognizes NBA aliases, and matches NHL teams by their full ESPN name. Thresholds and caps are unchanged. No new SharpAPI requests.
- **Previous picks:** No flags or past projections are rewritten. The next grading run grades four previously skipped Dec 31 NBA props and four Rangers picks (two of which are flagged goalie_change). Props for players absent from ESPN box scores remain skipped.

### tune: tighten NBA player props filters (props-v1)
- **Reason:** On Dec 31, 2026, props-v0 logged 231 plays and went 115-108-8 for -7.2 units. Plays with edges under 10 pp went 77-79 (-13.8 units); plays with edges from 10 to under 15 pp went 37-27 (+7.7 units). This change reduces the number of thin-edge and correlated props.
- **Filters:** New picks are logged as `props-v1`. Logging and showing a play now requires at least a 10.0 pp edge (previously 5 pp). Edges above 15 pp are still held for review and not logged.
- **Caps:** Highest edge first, with at most 1 prop per player per slate day, 3 per game and 20 per slate day (ET). Existing unflagged logged picks count toward these caps across repeated workflow runs. Letter grades remain on the original props scale for comparability.
- **Previous picks:** The first update flags props-v0 picks with no result and a future event start time as `old_formula`, excluding them from the record. Graded and already started picks are unchanged. The migration changes only the flag field, preserves CRLF, and is safe to repeat. Qualifying props are logged again as props-v1.
- **Board and tests:** Updated the cutoff explanation on the NBA props board and added `tests/test_nba_props_v1.py`. No new SharpAPI requests.

## 2026-12-31

### fix: apply injury penalties only to players who played recently (nfl-v3, nba-v4)
- **NFL:** a penalty now applies to any position, including quarterbacks, only if the player played for that team in at least one of its last 2 completed games. **NBA:** the player must have played in at least one of the team's last 3 completed games. Older absences get no penalty.
- **Data:** ESPN's free team schedule and per-game rosters, which include offensive linemen. The player must also be on the team's current ESPN roster. If roster or participation data cannot be loaded, that team gets no injury adjustment.
- **Weights:** unchanged, including 6.0 for a starting NFL quarterback who played recently and is now out. Caps remain 8.0 per team for NFL and NBA.
- **Previous picks:** the first board update with this fix flags all nfl-v2 and nba-v3 picks as bad_ratings before logging new picks, changing only the flag field and preserving CRLF. They are excluded from the record. Qualifying plays are logged again as nfl-v3 or nba-v4.

## 2026-12-31

### feat: small ESPN injury penalties for NFL, NBA and CFB; CBB left unchanged
- **Shared helper:** new `injuries.py` reads ESPN's free public injuries feed (the same source the NHL, NFL TD and NBA props scripts use). Only Out, Injured Reserve and Suspended count at full weight; Doubtful counts at half weight; Questionable, Day-To-Day and Active are ignored. Each sport has a switch: set `NFL_INJURY_ADJ=0`, `NBA_INJURY_ADJ=0` or `CFB_INJURY_ADJ=0` to turn it off. Any ESPN or parsing error means no adjustment, so board updates keep working. Applied penalties show in the board reasoning line as "Injury adj: Team -3.0 (QB X out 6.0)". No new SharpAPI requests.
- **NFL (nfl-v1 -> nfl-v2):** starting QB out = 6.0 points of team margin. The starting QB is the depth-chart QB1 or the team's season passing-yards leader (ESPN depth charts drop injured starters down the list). Lead RB (season rushing-yards leader) = 1.0. Top three season receiving-yards leaders = 1.0, 0.75 and 0.5. Depth-chart starting offensive linemen = 0.5 each. Top defenders (top two in tackles or the sacks leader) = 0.75; other depth-chart defensive starters = 0.5. Backups = 0. Cap 8.0 per team. Offensive losses lower the team's expected points; defensive losses raise the opponent's expected points.
- **NBA (nba-v2 -> nba-v3):** each unavailable player's penalty = (minutes per game / 34) x (1.4 + points per game / 16), using ESPN season averages, kept between 0.25 and 4.0. Players with fewer than 3 games this season are ignored, since the ratings already reflect the team without them. A typical star comes out around 2.5-3.5 and a rotation player around 0.5-1.5. Cap 8.0 per team. The penalty is split evenly between the team's offense and its defense, so it moves the margin but not the total.
- **CFB (cfb-v1 -> cfb-v2):** applied only when ESPN lists a college football injury dated within the last 21 days. QB = 5.0, any other player = 0.5, cap 6.0 per team. On 2026-12-31 ESPN's college football injury data held only four entries from 2020-2022, so no adjustment applies today. The USC cornerbacks reported out for USC @ Ole Miss are not in ESPN's data.
- **CBB:** no change and no version bump. ESPN's men's college basketball injuries feed and team injury lists returned no entries on 2026-12-31, so `update_cbb.py` carries a note explaining the no-op.
- **Caveat:** long-term absences (for example a QB on IR for weeks) may already be partly reflected in ratings or, for NFL and CFB, in the hardcoded ratings only loosely. Week 18 NFL teams may also rest starters.
- **Tests:** `tests/test_injuries.py` covers status weights, switches, NFL roles and cap, NBA ranges and cap, CFB weights, stale entries, point shifts, notes and fail-open loading.

## 2026-12-31

### fix: keep the NFL TD per-game cap across runs and link the record page
- The limit of 3 anytime TD plays per game now counts picks already logged for that game, so repeated updates cannot add more than 3. Plays already logged stay visible on the board. The record page links to the NFL anytime TD board and lists NFL-TD in its sport breakdown.

### feat: NFL anytime touchdown scorer model and board (nfl-td-v0)
- **Feasibility:** A temporary diagnostic workflow (since deleted) confirmed the SharpAPI free tier returns the NFL `anytime_touchdown_scorer` market for DraftKings and FanDuel: about 820 player rows across all 16 games, 5 pages of 200. Prices are Yes-only (no "No" side), plus team D/ST rows, which are ignored. `player_touchdowns` is Over-only (0.5 = anytime) and was not used.
- **Model:** Team implied points come from the DraftKings spread and total on ESPN's public scoreboard (total/2 +/- spread/2). Expected offensive TDs = implied points x 0.1061 (1,163 rushing+receiving TDs / 10,962 points in 2026 regular-season weeks 1-17 on ESPN; defensive and special-teams TDs are excluded by construction). Player share = 50% share of team rushing+receiving TDs + 50% opportunity share (carries + targets, +1 extra weight per red-zone touch and per touch inside the 5, from ESPN play-by-play), recency-weighted with a 5-game half-life, regressed toward a position prior (4 pseudo-games; RB 0.16, WR 0.09, TE 0.07, QB 0.06, FB 0.04, others 0.01, normalized over the team's players). Players with fewer than 4 games are not bet. Players ESPN lists Out, Doubtful, Injured Reserve or suspended, and players no longer on the roster, are removed and their share is redistributed. QB rushing TDs count; passing TDs do not. P(anytime TD) = 1 - exp(-team expected TDs x share).
- **Edge:** Model probability minus estimated no-vig probability. Because only Yes prices are offered, no-vig is estimated as the implied Yes probability / 1.20 (20% assumed hold). Plays from 4 pp, held for review above 15 pp, grades A+ to C- relative to 4 pp, at most 3 logged plays per game.
- **Logging & closing:** League `nfl-td`, market `Anytime TD`, pick "Player Anytime TD", model `nfl-td-v0`. Closing prices are snapshotted from pregame rows only and frozen at kickoff; CLV is the change in implied probability in percentage points (positive = beat the close).
- **Grading:** ESPN NFL box scores: rushing, receiving, kick/punt return, defensive and interception-return TDs count; passing TDs do not. A player not listed in the box score (usually inactive) is left ungraded rather than marked a loss.
- **Board:** New `nfl-td/board.html` lists plays, review and capped plays, then every game with its implied TDs and top 5 candidates (model %, market %, edge, grade). Final, live (player TD status from the ESPN box score) and record summary sections are included. Linked from `index.html` and the NFL board. `record.html`, `board-record.js`, `board-finals.js` and `board-live.js` treat Anytime TD CLV as percentage points.
- **SharpAPI budget:** TD odds are downloaded at most once every 45 minutes, after waiting for the next clock minute, with pages 6 seconds apart, and cached in `nfl-td/odds_cache.json`. Season stats are cached in `nfl-td/stats_cache.json` and only new finals are downloaded.
- **Tests:** `tests/test_nfl_td.py` covers implied points, TD conversion, Poisson probability, hold adjustment, shares, injury redistribution, per-game cap, review limit, CLV sign and grading.

## 2026-12-31

### fix: grade Diana Marcinkevica and document verified tennis results
- **Tennis grading:** Diana Marcinkevica ML +200 (vs Sarah Van Emst, UTR PTT Arnhem, Dec 31) is graded a win, 6-4 6-4, from LiveResult. ESPN does not list this UTR match, so the automatic grader skipped it. The other eight finished tennis picks were already graded earlier today; each was re-checked against LiveResult or TennisLive.
- **Manual results:** `tennis/manual_results.csv` now also has `winner`, `score` (winner's games) and `source_url` columns. The grader still reads `result`, `home_score` and `away_score`.
- **Closing lines:** No tennis close was captured at or after its scheduled start. Every remaining tennis close was snapshotted 3 to 17 minutes before the scheduled start, and the Moneva close (opposite price -10000) was already cleared. No close values were changed in this pass.

### fix: grade uncovered tennis matches and keep closing lines pregame
- **Tennis grading:** ESPN ATP/WTA scoreboards cover tour events such as Brisbane, but not the ITF and UTR matches already logged. Verified public results for those finished matches are stored in `tennis/manual_results.csv`, and grading applies them when ESPN has no result. Unverified matches stay ungraded.
- **Closing lines:** Close capture ignores live odds and odds rows whose event has already started, and it does not freeze a snapshot captured at or after the scheduled start. Moneyline snapshots with an off-board price of +/-5000 or longer, such as Yoana Moneva's opposite price of -10000, are not frozen as the close. That Moneva close and its CLV were cleared.
- **NHL:** Goalie confirmation continues to run. NHL picks use league `nhl`, and the record page groups leagues case-insensitively, so they are counted under NHL.

## 2026-12-30

### feat: NHL starting-goalie confirmation (nhl-v0)
- **ESPN:** Scoreboard competitors list probableStartingGoalie with status Expected or Confirmed. Daily ratings now also store roster goalie season shots against and saves from ESPN.
- **Adjustment:** When a starter is used, the opponent's expected regulation goals change by (team regressed SV% - starter regressed SV%) x 28 shots, capped at +/-0.40 goals. Goalie SV% is regressed with 900 prior shots toward the league average; the team's goalie usage is regressed with 300 prior shots. Poisson pricing is unchanged.
- **Logging:** If both starters are not confirmed, qualifying plays show as "Tentative — waiting on starting goalies" and are not logged. Once both are confirmed, the play is repriced and logged only if the edge is still at least 4 pp and at most 15 pp. From 30 minutes before puck drop, listed probable/expected starters are used; if none are listed, team-average goalies are used and noted.
- **Existing picks:** Before puck drop, once a logged NHL pick's goalies are usable, it is repriced. If it no longer clears 4 pp or exceeds 15 pp, flag is set to goalie_change and the change is appended to nhl/goalie_log.csv. Flagged rows stay excluded from the record, boards, and live tracker, and are ignored by dedup so a play can log again if it requalifies.

## 2026-12-31

### feat: per-league record summary at the top of each board; live colors by chance to hit
- **Live colors:** Live play cards are now colored by the live chance to hit: green at 60% or more, red at 40% or less, yellow in between. Decided plays get a stronger green or red. The card still shows the current state ("Ahead now", "Behind now", "Tied / push now") in a neutral secondary label.
- **Record summary:** New shared `board-record.js`, loaded on every sport board by `board-live.js`, adds a compact summary directly below the board header, reading `picks/picks.csv` in the browser with the same calculations as `record.html` (that league only; flagged picks excluded). Always visible: W-L-P, win %, units, ROI, today's units (ET), and the closing-line summary. Expandable: closing-line detail (spread/total and moneyline CLV separately, or prop CLV), splits by market or prop stat, record and units by grade, and the last 10 graded plays with final score, winner, result dot, EV tag, taken vs closed numbers and units. ROI is units divided by wins plus losses (pushes return the stake).
- **Tests:** `tests/test_board_record.js` covers the summary math and compares every league with `record.html`; `tests/test_live_probs.js` adds live-color cases.

## 2026-12-31

### fix: read NHL pregame projections in the live plays tracker
- **What changed:** `board-live.js` now reads the NHL note format ("Model projects Capitals 3.46 – Jackets 2.98 reg goals (exp final total 6.66)" and "ML: model 56.2%") so live NHL moneylines, puck lines and totals use the model's pregame goal projections. The NHL board, generated after the live tracker landed, already loads `board-live.js` through `final_section.py`.
- **Tests:** tests/test_live_probs.js adds an NHL note-parsing case (10 tests).

## 2026-12-30

### feat: NHL model and board (nhl-v0)
- **Ratings:** New build_nhl_ratings.py builds nhl/ratings.json daily from ESPN's free public NHL regular-season scoreboards (no API key). Computes opponent-adjusted regulation goals for and against per game with REGRESS_GAMES = 25.0 pseudo-games toward league average, empirical home-ice edge in regulation goals (clamped to [0.05, 0.35]), and OT/SO home win probability shrunk toward 50%.
- **Pricing:** price_nhl_game uses independent Poisson regulation goals with an empty-net / extra-attacker adjustment on 1-goal regulation outcomes (EN_SCORE = 0.18, EN_TIE = 0.20) and +1 goal for OT/SO ties. Prices moneyline (incl. OT/SO), puck line (+/-1.5), and total goals (exact push handling on whole numbers).
- **Calibration & guard:** Compares today and tomorrow's ESPN DraftKings NHL moneylines and totals against the model and keeps the previous ratings if the ML probability slope falls outside [0.70, 1.35] over at least 6 games. Initial build (631 games): home edge +0.107 reg goals, ML slope 1.033, ML MAE 2.42 pp, avg total diff +0.015 goals.
- **Board & plumbing:** New update_nhl.py fetches SharpAPI free-tier DraftKings + FanDuel NHL moneyline, puck_line, and total_goals in 1 request, notes ESPN Out/IR injuries and that starting goalies are not modeled, logs green plays (>= 4.0 pp, held for review > 15.0 pp) as league nhl / nhl-v0, and renders nhl/board.html with Final results. Extended picks_log.py, close_lines.py, grade_results.py, index.html, record.html, and .github/workflows/update.yml.
- **Tests:** Added tests/test_nhl.py covering ratings calibration, Poisson pricing, team matching, recommendation filtering, closing-line capture, and ESPN grading (OT/SO ML, puck line, whole-number total push).

## 2026-12-30

### feat: show taken and closing numbers on each record play
- **What changed:** record.html now shows the number taken and the closing number next to the EV tag in the overall record, units list, Latest results and Recent picks. Spreads include prices, totals show over/under, and moneylines and props show odds (props also show the lines if the line moved). Plays without a close show Close pending.

## 2026-12-30

### feat: +EV / -EV closing-line tags on the record page
- **What changed:** record.html now labels each pick +EV (green), -EV (red) or Even (gray) against its frozen closing line, or shows a dash when no close has been captured. Tags appear in the clickable overall record, the units list, Latest results and Recent picks. A summary near the top shows beat-the-close counts and percentage, average spread/total CLV, and per-league counts. Flagged picks remain excluded.
- **Rules:** Spreads and totals use the stored clv (positive = beat the close); any half-point counts. If the line is unchanged, the taken price and closing price are compared. Moneylines use no-vig probabilities when both sides are available, otherwise raw implied probabilities. Props compare a moved line first and prices when the line is unchanged. The breakdown tables' Beat close column uses the same rule.
- **Tests:** tests/test_record_ev.py runs the page script with Node.js and checks that the HTML escaping is intact.

## 2026-12-31

### feat: NBA player props board (props-v0)
- **What changed:** New `update_nba_props.py` builds `nba-props/board.html` for NBA points, rebounds and assists over/unders. Projection = recency-weighted per-minute rate from this season's ESPN game logs (half-life 10 games) x projected minutes (half recency-weighted minutes, half last-5 average), times small opponent pace and points-defense factors from `nba/ratings.json` (capped at +/-8%) and a shrunk home/away factor (capped at +/-6%). Players with fewer than 8 games of 5+ minutes, or listed Out/Doubtful or ruled out on ESPN's injury list, are skipped.
- **Edge and grades:** Edge is the model probability for the side minus the no-vig market probability, in percentage points. Probabilities use a normal distribution with continuity correction and the player's game-to-game SD (floors: points 3.0, rebounds 1.5, assists 1.2; rebounds and assists at least the Poisson SD). Plays are logged from 5 pp; above 15 pp they are held for review and not logged. Grades use the usual buckets relative to 5 pp, so the highest logged grade is B+ (A- would need 15.5 pp).
- **Logging:** Picks go to `picks/picks.csv` with league `nba-props`, model_version `props-v0`, market Points/Rebounds/Assists and pick like `Player Over 24.5`. Main lines only, best book per player and stat. `update_nba_props.py` keeps snapshot/close prices for these picks from its cached props download; CLV is in stat units (Over: close - taken, Under: taken - close), and when the line is unchanged the price move is converted at about 0.025 stat per cent.
- **Grading:** `grade_results.py` grades `nba-props` picks from ESPN box scores (final stat vs line; a player who did not play is graded push, since books void those props).
- **SharpAPI budget:** Props are downloaded at most once every 50 minutes and only in the first half hour of the hour (or whenever no cache exists), after waiting for the next clock minute so the other boards' requests have left the 12-per-minute window. The download uses `is_main_line=true` (about 3 pages of 200) and is capped at 8 pages, 6 seconds apart. Cached in `nba-props/odds_cache.json`; gamelogs are cached per ET day in `nba-props/player_logs.json`.
- **Site:** `index.html` and the NBA board link to the props board. The record page's By market table adds Points, Rebounds and Assists once such picks exist; By sport already lists any league.

## 2026-12-31

### data: flag nba-v1 picks for Dec 31 games as bad_ratings
- **What changed:** Set flag=bad_ratings on the 11 nba-v1 picks logged for Dec 31 games with the old hardcoded NBA ratings. Rockets @ Warriors picks and all nba-v2 picks are unchanged.

- **Tests:** The CBB dedup test fixtures now use game start times relative to the current time instead of fixed dates.

### feat: refresh NBA ratings from this season's ESPN results (nba-v2)
- **What changed:** `update_nba.py` used hardcoded offense/defense/pace ratings that were stale and too spread out: the slope of market spread on model spread for the Dec 30-31 games was 0.432. New `build_nba_ratings.py` writes `nba/ratings.json` from completed 2026-27 regular-season games on ESPN's free public scoreboards and box scores (492 games), using the same opponent-adjusted method as CBB with light regression (3 pseudo-games). `update_nba.py` loads that file and keeps the hardcoded ratings only as a fallback. The Update Boards workflow refreshes the ratings once per UTC day without the SharpAPI key and restores the previous file if a refresh fails.
- **Scale:** Offense and defense are stored as league average + 2 x (additive rating - league average), the scale the unchanged formula pace x (off + opp def) / 2 / 100 expects. The 2.8 home edge is unchanged.
- **Measured:** Slope of market spread on model spread for 9 games on Dec 30-31 went from 0.432 to 0.968 (0.953 over the 8 games with a spread at build time). Season-to-date margin MAE on 492 completed regular-season games went from 12.44 to 10.77.
- **Guard:** The daily build compares ESPN market spreads for today and tomorrow with the model and keeps the previous ratings if the slope is below 0.8 with at least 6 games. Tests fail if `nba/ratings.json` has no `spread_slope`, or if it is below 0.8 or above 1.25.
- **Version:** New NBA picks are logged as `nba-v2`. Cutoffs stay at spread 2.0, total 3.0, moneyline 4.0 pp, and review limits are unchanged.

## 2026-12-30

### data: flag pre-calibration cbb-v2 picks as bad_ratings
- **What changed:** Set flag=bad_ratings on 60 of the 62 cbb-v2 picks logged at 10:37 AM ET on 2026-12-30, before the CBB ratings calibration fix. The other two remain flagged duplicate. Picks logged after the fix are unchanged.

### pause: stop logging new cbb-v2 picks while ratings are recalibrated
- **What changed:** `update_cbb.py` has a switch, `CBB_PICKS_PAUSED`. While it is True, the CBB board still shows projections and plays, plus the note "CBB picks paused while ratings are recalibrated", but `save_picks` is not called, so no new CBB picks are logged. It was turned on in commit 7a301ca and turned off again after the calibration below passed.

### fix: cbb-v2 ratings were compressed because of a scale mismatch with the projection formula
- **Cause:** The opponent adjustment estimates additive efficiencies, where a matchup's expected points per 100 possessions is team offense + opponent defense - league average. The projection formula, which is unchanged, averages them: pace x (off + opp def) / 2 / 100. Averaging halves every efficiency difference from the league average, so projected margins were about half of what the ratings implied. This was not caused by regression (3 pseudo-games), the schedule adjustment (converged by 20 iterations), dropped non-D1 games, or possession estimates (league average 69.6 possessions).
- **Fix:** `build_cbb_ratings.py` stores offense and defense as league average + 2 x (additive rating - league average), which is the scale the averaging formula expects. This is a unit conversion for that formula, not a multiplier on the spread. Pace, the formula, the 3.2 home edge, cutoffs, and review limits are unchanged.
- **Measured:** Across 43 of today's games with an ESPN/DraftKings spread, the slope of market home margin on model home margin went from 2.098 to 1.049. Season-to-date margin MAE on 2,299 completed D1 games went from 10.92 to 8.57, and margin bias from -4.33 to -1.21. Totals slope went from 1.622 to 0.915.
- **Examples after:** Toledo @ Michigan, model Michigan -14.7 vs market -25.5 (before: -9.0). Duke @ Georgia Tech, model Duke -17.3 vs market -20.5 (before: -7.0). Michigan's rating reflects its results, including losses to Creighton by 26 and Miami by 27.
- **Check:** The daily ratings build regresses the day's ESPN market spreads on the model spreads and keeps the previous ratings if the slope is below 0.8 (with at least 15 games). Tests fail if `cbb/ratings.json` has no `spread_slope`, or if it is below 0.8 or above 1.25.

### fix: CBB board crashed writing pick explanations (KeyError: None)
- **Cause:** After the team-name grouping change, a logged pick keeps the chosen book's own spelling of the game. When that spelling is one the ratings aliases do not recognize (the game itself was matched through the other book's spelling or the event id), the explanation step looked up `ratings[None]` and `update_cbb.py` exited with `KeyError: None`. The workflow restored the previous CBB files, so `cbb/board.html` stayed at its 15:37 UTC version through the later updates. Run logs show this KeyError, not a string-line TypeError.
- **Fix:** Each CBB spread, total, and moneyline recommendation now carries the team keys resolved when the game was projected, and the explanation step uses those keys. If a team still cannot be resolved, the explanation is skipped and logged instead of failing the board. The temporary keys are removed before picks are saved.

### fix: stop duplicate CBB picks from team-name variants
- **What changed:** DraftKings and FanDuel sometimes spell the same team differently ("Loyola (MD)" / "Loyola Maryland", "Saint Bonaventure" / "St. Bonaventure", "Saint Josephs" / "Saint Joseph's"). The CBB board grouped odds by the raw "Away @ Home" text, so one game could be evaluated twice and log the same spread twice. CBB odds are now grouped by SharpAPI event_id (or by the matched teams when no event_id is present), and each spread side takes the best available line and price across books. Logged game and team names keep the chosen book's own spelling so closing-line capture still finds its rows.
- **Dedup:** `picks_log` compares CBB spread and moneyline sides, and game names, by canonical team key from `cbb/ratings.json` aliases, so a spelling variant cannot log a play that is already logged. Other leagues are unchanged.
- **Fix (same day):** The regrouping compared spread lines across books, and SharpAPI sends some lines as strings, so `update_cbb.py` failed with a TypeError from the 15:48 UTC update onward and the CBB board stayed at its 15:37 UTC version. Lines and odds are now converted to numbers before comparison.
- **Not changed:** `picks/picks.csv` was not edited. Two duplicate cbb-v2 spread pairs logged at 15:37 UTC on 2026-12-30 remain in the log.

### feat: rate every Division I team in the CBB model (cbb-v2)
- **What changed:** The CBB board now rates all 365 Division I teams instead of the 29 hand-set teams, so games between any two rated D1 teams can be projected. New `build_cbb_ratings.py` writes `cbb/ratings.json` (offense, defense, pace, D1 games played, ESPN team id, and name aliases), and `update_cbb.py` loads it, falling back to the original 29 hand-set ratings only if the file is missing. The Update Boards workflow refreshes the ratings once per UTC day without the SharpAPI key, the same way tennis ratings refresh, and restores the previous file if a refresh fails.
- **Data source:** ESPN's free public D1 team list, daily D1 scoreboards and game box scores for the 2026-27 season. Possessions are estimated as FGA - OREB + turnovers + 0.475 x FTA. Ratings are opponent-adjusted offense and defense (points per 100 possessions) and pace (possessions per game) on the same scale as the old ratings, adjusted to a neutral site with the model's 3.2-point home edge, and regressed toward the D1 average by 3 pseudo-games. Games against non-D1 opponents are dropped. Teams need at least 5 D1 games to be rated.
- **Not changed:** The projection formula is unchanged: points = pace x (team offense + opponent defense) / 2 / 100, home edge 3.2 (0 at ESPN neutral sites), moneyline win probability from margin / 11.0.
- **Names:** Team matching now uses the aliases in `cbb/ratings.json` (ESPN location, display, short and mascot names plus common variants), still requiring the whole school name, optionally followed by its mascot.
- **Version and cutoffs:** New CBB picks are logged as `cbb-v2`. Temporary stricter cutoffs in `picks_log.CBB_V2_EDGE_CUTOFFS`: spread 3.0 (was 2.0), total 4.5 (was 3.0), moneyline 6.0 pp (was 4.0). They stay until about 30 graded cbb-v2 picks, when the weekly review may lower them. Grades for cbb-v2 are relative to the new cutoffs. Review limits are unchanged (spread > 10, total > 15, moneyline > 15 pp). Older cbb-v1 picks are not changed.
- **Logging:** Each run prints every projected game's model margin and total next to the market spread and total, and lists odds events it could not project.

## 2026-12-30

### feat: add clickable units breakdown to live record
- 2026-12-30: Made the Live record Units figure expandable into a newest-first, per-play units breakdown of graded clean picks, with running totals and sport and market subtotals.

### feat: add experimental tennis model (tennis-v0)
- **What changed:** Added an experimental surface-adjusted Elo tennis model (`build_tennis_ratings.py`, `tennis/ratings.json`, `tennis_names.py`, `update_tennis.py`, `tennis/board.html`) covering ATP and WTA singles moneylines against DraftKings and FanDuel lines.
- **Ratings:** 50/50 blend of overall Elo and surface Elo (Hard, Clay, Grass; surface weight ramps linearly over the first 5 surface matches) using standard match-count K-factor decay (`250 / (n + 5)^0.4`). Built from free public match history: `Aneeshers/tennis-sackmann-archive` (2022-2024 ATP/WTA main + qual/Challenger/ITF, mirroring Jeff Sackmann's offline repos), `minmaxxxer/atp-wta-matches-with-odds` (2025-2026 ATP/WTA singles, updated weekly), and recent completed singles matches from ESPN's public ATP/WTA scoreboards. Players with fewer than 20 rated matches or unmatched/ambiguous names are skipped.
- **Picks & grading:** Moneyline only, 4.0 pp no-vig edge cutoff, >15.0 pp held for review, letter grades via `picks_log.grade_for`, closing-line capture via `close_lines.py`, and result grading from ESPN ATP/WTA scoreboards in `grade_results.py` (retirements and walkovers marked `void`).
- **Workflow & UI:** Added `update_tennis.py` to the 10-minute `Update Boards` loop (1-2 extra SharpAPI requests per iteration) plus a once-daily ratings refresh. Added Tennis link to `index.html`, `TENNIS` to `record.html`, and full board parity (ET start times, grades, reasoning, review section, Final section).

All notable changes to the CBB, NFL and NBA projection models and pick log.

## 2026-12-29

### feat: show final scores and winners on boards and record
- 2026-12-29: Added a Final section to all four generated sport boards for clean picks from the last 48 hours, showing final scores, the winning team and win/loss/push dots; the record page now also marks the winning team.

### fix: backfill letter grades for earlier clean picks
- 2026-12-29: Filled empty letter grades for 5 clean picks (3 with results, 2 pending) from their logged edges using the existing `grade_for()` scale; flagged picks were left unchanged.

### feat: expand the overall record into a list of picks
- **What changed:** On `record.html`, clicking the overall W-L-P in Live record opens every graded clean pick, newest first. Green dots mark wins, red dots losses and gray dots pushes. Each pick shows its Eastern start time, league, game, line and odds, grade, final score and CLV when available. Pending picks are in a separate collapsed group; flagged picks remain excluded.

### fix: loop scheduled board updates every 10 minutes
- **What changed:** Update Boards now starts at minutes 7 and 37 of each hour. Each scheduled run performs five full updates in one job, starting ten minutes apart, and commits and pushes after every update. The job times out after 58 minutes and remains serialized by the existing concurrency group. Manual runs default to one update and accept a `loops` input from 1 to 5.
- **Failures:** A failed script is logged, its partial output is restored, and the remaining scripts and later iterations continue. The job fails at the end only if no iteration succeeded.
- **Why:** GitHub's scheduled triggers were starting only about every 40–45 minutes, delaying the boards, closing-line snapshots and live record. Existing API pagination and rate-limit pauses are unchanged; the repository is public, so standard GitHub Actions runners are free.
- **Not changed:** Model ratings, pick selection and confidence grades.

### feat: auto-grade finished picks and show a live record
- **What changed:** Added `grade_results.py` to the 10-minute Update Boards workflow, after the board updates and closing-line capture. It fills final scores and win/loss/push results for spreads, totals and moneylines from ESPN's free public scoreboards, including flagged picks for history. Scoreboards are cached per run, and games that cannot be matched confidently are skipped and logged.
- **Record page:** Added a Live record section at the top of `record.html`, counting only clean picks. It shows overall and breakdown results by sport, market and grade, units at the logged odds, separate point and moneyline CLV, pending picks and the last update in Eastern time. Pick lists show result badges and CLV. The page parses quoted CSV fields, and new saved notes replace commas with semicolons.
- **Not changed:** Model ratings, pick selection and confidence grades.

### feat: show game date and Eastern start time on all four boards
- **What changed:** Every play card and REVIEW card on the CBB, CFB, NFL and NBA boards shows the game's date and start time next to the matchup, e.g. "Tue Dec 29 · 5:30 PM ET". The shared `start_time_html` helper converts `event_start_time` to America/New_York with `zoneinfo`, so EST and EDT are both handled. Cards with no start time show only the matchup.
- **Not changed:** Display only. Pick selection, ordering, grades, explanations, deep links, tap behavior, mobile layout and the `picks/picks.csv` schema are unchanged.
- **Verification:** All changed scripts compile. Mocked renders of all four boards cover play and review cards, UTC dates that cross into the previous Eastern day, EST and EDT, missing or invalid start times, and preservation of existing links, grades and explanations.

### feat: add moneyline plays to all four boards
- **What changed:** The CBB, CFB, NFL and NBA odds downloads now include the DraftKings and FanDuel moneyline (`market=point_spread,total_points,moneyline`; pagination limits and pacing unchanged). Each board converts the model's projected home margin - including the neutral-site logic - into a home win probability with a normal CDF: p = Φ(margin / SD), with SD NFL 13.5, CFB 16.0, CBB 11.0, NBA 12.0 (`ML_SD` in `picks_log.py`). The market probability is the no-vig implied probability from that book's two moneyline prices. A side becomes a play when model probability minus market probability is at least 4.0 percentage points (`ML_CUTOFF`). Cards read like "Clemson ML (+145) @draftkings" with market "Moneyline" and the edge in percentage points (pp). Each book is judged on its own prices; if both books qualify on the same team, the larger edge is kept.
- **Grades and guardrail:** Moneyline grades use `grade_for` with the 4.0 pp cutoff and the same ratio buckets. A moneyline edge over 15 pp is held for review and not logged.
- **Reasoning:** e.g. "Model gives Clemson a 47% win chance vs 41% implied by +145 (no-vig). Model fair ~-1.2." When a spread play and a moneyline play back the same team in the same game, both are shown and each reasoning line adds "Correlated with the spread/moneyline play on this team." Notes stay comma-free.
- **Logging:** Moneyline plays are logged with market `Moneyline`, pick "Team ML", and line = odds = the American odds taken. pick_id = league|event_id|Moneyline|team. A new last column, `ml_opp_odds`, stores the other side's odds at the same book when logged.
- **Closing lines:** For Moneyline rows, each run snapshots the picked team's current ML odds at the logged book (falling back to the other free-tier book) into `snap_line`, and the other side's ML odds at that book into `snap_odds`. These freeze into `close_line` / `close_odds` at the start time. CLV for moneylines = (closing no-vig implied probability - taken no-vig implied probability) x 100, in percentage points; positive means we beat the close. The taken price is de-vigged with `ml_opp_odds`; if that is missing, its raw implied probability is used. The close is de-vigged with `close_odds`, or used raw if the other side was not captured.
- **Deep links:** Moneyline cards use the deep link on the book's moneyline odds row, with the same SharpAPI deep-link fallback as other plays.
- **Starting settings:** The 4.0 pp cutoff, 15 pp guardrail and SD values are starting estimates; the weekly review should check moneyline CLV once games are graded.
- **Verification:** Changed scripts compile. Mocked tests cover the margin-to-probability conversion for all four SDs, implied and no-vig math, the 4.0 pp cutoff, grading, the 15 pp guardrail, logging (pick_id, line = odds, ml_opp_odds, no duplicates, CRLF kept), moneyline snapshots with book fallback, close freezing, and CLV sign. Mocked board builds on all four scripts produced moneyline cards and review holds.

### fix: flag CFB spread picks logged with home advantage at neutral-site bowls
- **What changed:** Nine unflagged CFB spread rows logged before commit 7452ac5 (neutral-site fix, 2026-12-29 16:33 UTC) are now flagged `neutral_hfa`: Clemson -3.0 (Oklahoma State @ Clemson), SMU +7.5 (SMU @ UCLA), Penn State +5.5 (Penn State @ Kentucky), Iowa +9.5 (Iowa @ Notre Dame), Nebraska +2.5 (Florida @ Nebraska), Wisconsin +2.5 (Oklahoma @ Wisconsin), Oregon -4.5 (Houston @ Oregon), Missouri -2.5 (Baylor @ Missouri) and Utah +1.5 (Miami Florida @ Utah). ESPN's scoreboard marks every one of these bowl and playoff games neutralSite = true.
- **Why:** Those picks were projected with 2.5 points of home advantage for the listed home team at a neutral site. The flag keeps them out of the model record; flagged rows are ignored when deduplicating, so a spread play that still qualifies on the neutral-site model can be logged again.
- **Not changed:** CFB totals (home edge does not affect totals); seven CFB spread rows at neutral sites that were already flagged `bad_feed` or `bad_ratings` (Oklahoma State +3.0, Utah +7.5, Texas +9.5, the earlier Utah +1.5, BYU +3.5, Notre Dame -3.5, Iowa +3.5). No Clemson -3.5 row exists in the log. Only flag values changed; CRLF line endings are kept.

### fix: remove home advantage at CFB and CBB neutral sites
- **What changed:** CFB and CBB match SharpAPI events to ESPN's public scoreboard by Eastern date and both teams. ESPN data is cached for each date within a run, and CFB reuses the downloads already made by its schedule filter. Neutral-site spread projections use no home advantage. Campus games retain CFB home field (2.5) and CBB home court (3.2).
- **Fallback:** An unmatched CFB game from Dec 13 through Jan 20 is treated as neutral unless ESPN identifies a matching campus game. Unmatched CBB games and CFB games outside that window retain home advantage.
- **Explanations:** Neutral-site spread picks now say "neutral site - no home edge". A dash replaces the comma because the record page splits saved notes on commas. Totals, letter-grade logic, NFL, and NBA are unchanged.
- **Old behavior:** CFB and CBB always added home advantage to the listed home team, including bowls and basketball tournaments.
- **Verification:** Changed scripts compile; mocked tests cover neutral games, campus games, unmatched games, fallback date boundaries, caching, and ESPN failures.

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

### fix: CFB team-name matching (shadowed aliases)
- **What changed:** `match_team()` in `update_cfb.py` now picks the longest alias contained in the team name instead of the first alias in dictionary order. Added aliases for the 5 rated teams that had none: Arkansas State, Coastal Carolina, Marshall, Georgia Southern, Old Dominion. Spread-side matching (`_sel_matches`) uses the same longest-alias rule, so an "Iowa State" selection is no longer read as "Iowa" (and likewise for Oklahoma/Oklahoma State, etc.).
- **Old behavior:** a shorter alias listed earlier won. 13 rated teams were matched to the wrong team: Michigan State→Michigan, South Alabama→Alabama, Iowa State→Iowa, Texas Tech→Texas, Oklahoma State→Oklahoma, Arizona State→Arizona, Utah State→Utah, Oregon State→Oregon, Washington State→Washington, Virginia Tech→Virginia, Georgia Tech→Georgia, Arkansas→Kansas, Texas A&M→Texas. Arkansas State→Kansas State and Georgia Southern→Georgia were also wrong, and Coastal Carolina, Marshall and Old Dominion never matched.
- **Why:** today's Pop-Tarts Bowl, Oklahoma State Cowboys @ Clemson Tigers (5:30 PM ET), was projected with Oklahoma's ratings (33.0 / 21.0) instead of Oklahoma State's (28.5 / 23.0).
- **Verification:** every one of the 90 rated teams, bare and with a mascot, now maps to itself (0 mismatches; 18 name variants were wrong before). Oklahoma State Cowboys → Oklahoma State, Clemson Tigers → Clemson. The 2:00 PM ET Birmingham Bowl, East Carolina Pirates @ South Carolina Gamecocks, maps South Carolina correctly, but East Carolina has no rating, so that game is not projected (unchanged by this fix).
- **Live pick at 8:00 AM ET:** the 13:00 UTC run logged CFB `Oklahoma State +3.0` (Oklahoma State @ Clemson) with edge 4.5, model fair ~+1.5, using Oklahoma's ratings. With the correct Oklahoma State ratings and the old formula, the model is Clemson by 0.2 (Oklahoma State +3 edge 3.2). See the defense-sign entry for the final numbers.
- **Expected effect:** CFB projections use the right team's ratings. Games involving the previously unmatched teams can now be projected.

### fix: CFB pick logging, closing-line capture, and big-edge guardrail
- **What changed:** `update_cfb.py` now carries `event_id` and `event_start_time` from the SharpAPI odds rows onto each recommendation, and passes `line` (the line taken) and `side`, so logged CFB picks get `pick_id` = `cfb|event_id|market|side` and the line taken in `line`. It calls `close_lines.update_closing("cfb", rows)` after logging, which snapshots the current line into `snap_*` and freezes the close at kickoff. It applies `split_review`, so edges over 15 on a total or over 10 on a spread go to the amber REVIEW section and are not logged. `close_lines.py` needed no change: it filters on the `league` value written by `save_picks`, which is `cfb`.
- **Old behavior:** CFB picks were logged with `pick_id` = `cfb|game|market|side`, blank `event_id`/`event_start_time`, and no closing-line snapshots, so they could not be graded against the close. Every CFB edge above the cutoff was shown and logged, with no guardrail.
- **Why:** CFB was added after the Dec 29 logging fixes and did not get them.
- **Expected effect:** CFB picks can be graded against the closing line like CBB, NFL and NBA, and implausible CFB edges are held for review. Checked locally with mocked odds: logged CFB rows have `event_id`, `event_start_time` and `snap_line`, and a mocked 25.8-point spread edge was held for review and not logged.

### fix: CFB and NFL defense sign in projections
- **What changed:** `project()` in `update_cfb.py` and `update_nfl.py` now computes each team's points as (team offense + opponent defense allowed) / 2. Both ratings are points per game, so no rescaling is needed. Home field (2.5) is unchanged.
- **Old behavior:** points = (offense + (22 − opponent defense allowed) + 22) / 2. Subtracting the opponent's points allowed meant a strong defense raised the opponent's projected points.
- **Why:** same class of bug fixed in NBA and CBB earlier today; it reversed how defense affected spreads and distorted totals.
- **Before → after (model numbers):**

| Game | Old margin (home) | Old total | New margin (home) | New total |
|---|---|---|---|---|
| NFL Philadelphia Eagles @ Carolina Panthers | Panthers +1.5 | 44.0 | Eagles by 4.5 | 42.0 |
| NFL Baltimore Ravens @ Cincinnati Bengals | Bengals -2.5 | 48.5 | PK | 46.0 |
| CFB Oklahoma State @ Clemson (also alias fix) | Clemson -1.5 (as Oklahoma) | 56.0 | Clemson -5.8 | 48.8 |
| CFB Houston @ Oregon | Oregon -3.0 | 55.5 | Oregon -8.0 | 52.5 |

On the live line Clemson -3 / Oklahoma State +3: old model Oklahoma State +3 edge 4.5 (logged); alias fix only, Clemson by 0.2, Oklahoma State +3 edge 3.2; both fixes, Clemson -5.8, so Clemson -3 edge 2.8 and the side flips to Clemson. Model total 56.0 → 48.8. The already logged Oklahoma State +3 row stays in `picks/picks.csv` (not flagged).

- **Logged NFL picks:** Ravens +7.5 was logged with edge 5.0 (fair ~-2.5); with the fix the model is PK, so the edge vs +7.5 is 7.5. Under 51.5 was logged with model total 48.5 (edge 3.0); new model total 46.0 (edge 5.5). Both logged rows are flagged `old_formula`.
- **Expected effect:** a strong opposing defense now lowers a team's projected points, and totals sit closer to market levels.

### fix: flag NFL picks logged under the old formula
- **What changed:** `flag` = `old_formula` on the two NFL rows in `picks/picks.csv` (Ravens @ Bengals spread and total). Existing flags are kept and new ones appended with `;`.
- **Old behavior:** both rows had a blank `flag`.
- **Why:** they were logged before the NFL defense-sign fix, so their recorded edges come from the old formula.
- **Expected effect:** the weekly review can exclude them from tuning, as with the CBB/NBA old-formula rows.

## 2026-12-29

### fix: pick logging ignores old_formula rows for deduplication
- **What changed:** `save_picks()` in `picks_log.py` no longer treats rows whose `flag` contains `old_formula` as duplicates. Corrected-model plays are logged as new rows; if a new `pick_id` is already used, a unique suffix such as `|v2` is added. Existing rows are kept unchanged, and corrected picks still cannot be logged twice.
- **Why:** the old rows blocked Clemson +10.5 and Over 140.5 at Virginia @ Clemson, Bryant +1.5, Ravens +8.5, and Ravens @ Bengals Under 51.5.
- **Expected effect:** current plays are logged with `event_id` and get their own line snapshots and closing lines. `close_lines.py` already processes every row independently, so it needed no change. The CFB Oklahoma State +3 row was left alone.

### fix: CBB team and spread matching requires the whole school name
- **What changed:** `match_team()` in `update_cbb.py` now takes the longest alias at the start of the team name and matches only when the rest of the name is empty or is that team's mascot. Other teams return `None` and their games are not projected. Added the `boise state` alias. Spread selections use the same matching rule.
- **Why:** substring matching read Southern Illinois as Illinois, Arizona State as Arizona, and Texas A&M-Corpus Christi and East Texas A&M as Texas.
- **NBA:** `match_team()` in `update_nba.py` correctly maps all full NBA team names and is unchanged. NBA spread-selection matching treated "Charlotte Hornets" as "Nets" because it checked substrings; it now requires whole words.
- **Expected effect:** CBB projections and spread picks use only the intended school's ratings and lines.

## 2026-12-29

### fix: model record counts only clean picks
- **What changed:** `picks/picks.csv` now marks the CFB Oklahoma State +3.0 pick (Oklahoma State @ Clemson, logged 2026-12-29T13:00:14Z) as `bad_ratings`. `record.html` excludes every row with a non-empty `flag` from the total, league counts, and recent picks, and shows how many picks were excluded. `save_picks()` in `picks_log.py` likewise ignores every flagged row for deduplication, instead of only `old_formula` rows.
- **Old behavior:** the model record counted and listed all logged picks, including flagged ones. The Oklahoma State pick was unflagged.
- **Why:** the Oklahoma State pick used Oklahoma's ratings because of the CFB alias bug fixed earlier today. The user asked for the record to count only clean picks.
- **Expected effect:** the record shows only unflagged picks, and any future flag excludes a pick automatically. Flagged rows remain in the full CSV log. A corrected play can be logged once without being blocked by a flagged row, while clean picks still cannot be logged twice.

## 2026-12-29

### fix: closing-line snapshots for abbreviated spread selections and fallback books
- **What changed:** `close_lines.py` now matches spread picks using SharpAPI's home/away `selection_type`, with fallback matching for full names and NFL/NBA team-name variants. It saves the same book's current pregame main line for that side even when the line moves, ignoring alternate and live lines. If the original book has no main line, it uses the other free-tier book (DraftKings or FanDuel). New `picks/picks.csv` columns `snap_book` and `close_book` record the source of the snapshot and frozen close; the original `book` and `line` are unchanged.
- **Why:** DraftKings listed the Ravens spread as `BAL Ravens`, while the logged pick was `Baltimore Ravens +8.5`. `update_nfl.py` recognized that selection and logged the pick, but `close_lines.py` required the full logged team name, so the new Ravens snapshot stayed empty. The older FanDuel Ravens spread had stopped updating at 2026-12-29 07:27 UTC.
- **Verification:** six mocked test cases passed for CBB, CFB, NFL and NBA, including line moves, opposite sides, alternate lines and fallback books. The live Update Boards run [52558017742](https://github.com/BartTucker/SportsModel/actions/runs/52558017742) saved the new Ravens pick at +8.5 (-115) from DraftKings; the older FanDuel pick fell back to DraftKings and recorded that book.

## 2026-12-29

### fix: closing-line snapshots for CFB games missing from downloaded odds
- **What changed:** `close_lines.py` now fetches pregame DraftKings and FanDuel odds by event ID from the free SharpAPI `/api/v1/events/{eventId}/odds` endpoint when a logged pregame CFB or NBA pick has no main line in the downloaded odds. Picks for the same event and market share one request. If the request fails, the previous snapshot is kept.
- **Why:** `update_cfb.py` downloads at most six pages of 50 odds rows and passes that data to closing-line capture. Every recent CFB run reached 300 rows. SharpAPI returns games in chronological order, so earlier games can fill those pages. Both Oklahoma State @ Clemson picks stopped getting snapshots after 2026-12-29 14:50 UTC; the log of the later runs had no spread candidates for that game. The CFB board itself is unchanged.
- **NBA totals:** if an NBA total still has no marked main line, the snapshot uses the original book's pregame total for the picked side whose implied probability is closest to 50%, or the other free-tier book if needed. Marked main lines always take priority, and live lines are ignored.
- **Verification:** 10 mocked tests passed, covering missing CFB odds, existing data, fallback books, request errors, closing-line freezing, and NBA alternate totals.

## 2026-12-29

### feat: reasoning under each pick on all four boards
- **Grades:** each play card now also shows a confidence letter grade next to the pick. `grade_for(market, league, edge)` in `picks_log.py` divides the edge by the league and market cutoff (spreads: CBB/NBA/CFB 2.0, NFL 1.5; totals: CBB/NBA/CFB 3.0, NFL 2.5). Minimum ratios: 1.00 C-, 1.35 C, 1.70 C+, 2.05 B-, 2.40 B, 2.75 B+, 3.10 A-, 3.45 A, 3.80 A+. Held-back cards are labeled "review". A final `grade` column is added to `picks/picks.csv` for new picks; existing picks stay blank. Each board includes a legend explaining that the grade reflects edge size and is not a guarantee.
- **What changed:** CBB, NBA, NFL and CFB boards now show a short muted explanation under every play and every REVIEW card. The shared `pick_reasoning.py` builds it from the model's projection, market line, offense and defense ratings, pace (basketball), and the home edge applied to spreads. New picks save the same explanation in the existing `note` column of `picks/picks.csv`; existing rows are unchanged.
- **Why:** show why the model likes each pick. Projections, pick selection, deep links and tappable cards are unchanged.
- **Verification:** all scripts compile, and mocked renders across all four boards confirmed unchanged picks and links, explanations of at most 200 characters, and preservation of existing log rows.

## 2026-12-29

### fix: fetch all pregame main spread and total odds
- **What changed:** update_cfb.py, update_cbb.py, update_nba.py and update_nfl.py now request only pregame main-line spreads and totals from DraftKings and FanDuel, with 200 rows per page. They follow SharpAPI cursor pagination for up to 10 pages, keep the 6-second pause between pages and existing rate-limit retries, and warn if data remains unfetched. CFB logs which downloaded games can be evaluated.
- **Why:** recent runs reached every script's previous download cap (CFB 300 rows, CBB 150, NBA 150, NFL 250), leaving later games such as Oklahoma State @ Clemson and Houston @ Oregon out of the CFB projections.

### fix: queue board updates and retry pushes after concurrent commits
- **What changed:** Update Boards uses a concurrency group so overlapping runs queue without cancelling the active run. Before pushing, the workflow pulls with rebase and autostash, then pushes. It tries up to 3 times, waiting 5 seconds between attempts, and aborts a conflicted rebase without force-pushing.
- **Why:** run 52559458291 failed to push because another commit landed on main during the run. The schedule and secret references are unchanged.
- **Verification:** all four scripts compile, the workflow YAML is valid, and mocked pagination tests and local Git tests for concurrent commits, conflicts, and no-change runs pass.

## 2026-12-29

### fix: limit all boards to real scheduled games and correct CFB team matching
- **What changed:** CBB, CFB, and NBA boards now recommend only pregame events starting within the next 48 hours; NFL uses the next 7 days. Events with TBD or placeholder teams, and events marked as futures, specials, live, cancelled, or finished, are excluded. CFB events must also appear on ESPN's college football scoreboard. If ESPN is unavailable, CFB recommendations are withheld for the affected date. Closing-line capture still receives the full odds download.
- **Team matching:** CFB now matches whole school names and explicit aliases, optionally followed by the team's own mascot. "Miami Florida", "Miami (FL)", "Miami FL", and "Miami Hurricanes" map to Miami; Miami (Ohio) returns no rating. Similar collisions, such as Florida Atlantic mapping to Florida, are fixed. CBB already used whole-school matching, and no comparable CBB collisions were found against ESPN's team list.
- **Pick log:** Flagged 13 CFB picks from the 11:13 AM ET run as `bad_feed`. These were for Jan. 14–15 ET playoff matchups that ESPN lists as TBD. Flagged Utah +1.5 against "Miami Florida" as `bad_ratings`, because that real Miami @ Utah pick used Florida's ratings. Kept 15 other clean CFB picks for real bowl games, plus the earlier Clemson -3.0. No Clemson -3.5 duplicate was logged. All new CBB, NBA, and NFL picks from that run were within their time windows.
- **Duplicate display:** CFB now shows one recommendation when different sportsbooks spell the same matchup differently, such as Miami FL @ Utah and Miami Florida @ Utah.
