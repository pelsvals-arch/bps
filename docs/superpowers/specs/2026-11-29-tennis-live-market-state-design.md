# Tennis Live Market State Design

**Intent.** The live panel currently shows generic `home_score` / `away_score` fields, which is wrong for tennis: those numbers are sets won, while the researcher needs match-winner, set-winner, total-games and game-handicap context. Show a tennis-specific score structure and score-derived market states.

**Approaches.** (1) Rename the two columns only — rejected, the underlying concept stays wrong. (2) Join live events with bookmaker lines — rejected, the live feed has no live odds and that is a separate subsystem. (3) Parse SofaScore's tennis score into sets/games/points and derive market states — chosen.

**Chosen design.** In `src/betdash/live/sofascore.py`, replace `home_score` / `away_score` with `score` (`sets`, `games`, `points`, `current_set`, `completed_sets`) and `market_states` (match winner, current-set winner, total games played, current-set game handicap). Keep transport, parser source, TTL and last-good cache unchanged. In `dashboard.py::_render_live_scoreboard`, show a readable `score_summary` and `market_states` column and caption that these are score-derived states, not bookmaker lines or odds.

**Non-goals.** No live odds, no new dependencies, no schema or model changes, no betting recommendations, no GitHub actions.

**Constraints.** Python `>=3.12,<3.13`; TDD RED→GREEN; full pytest green; contextual commits; no new network calls; retain Russian/English captions style already used in the dashboard.
