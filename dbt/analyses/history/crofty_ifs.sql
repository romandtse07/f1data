-- One "if" line per driver for next_race: one way to combine scenario_reasons (an app may do
-- otherwise). Each driver draws one reason at random, then a scenario weighted by that reason's
-- score (how plausible), then a line of that scenario weighted by crofty_lines.weight (how long
-- since). Rarity only picks among a scenario's lines, so it can't carry a long shot: a backmarker
-- win scores 0 for tier, near 0 for odds. next_race is the next round on the calendar; to replay
-- a past one as if before it, build with
--   dbt build --select next_race+ --vars "{crofty_if_race: '2024/13'}"
-- then compile and run this (target/compiled/f1data/analyses/history/crofty_ifs.sql).
with lines as (
  select *
  from {{ ref('crofty_lines') }}
  where scenario is not null and weight > 0
),

-- A reason's scenarios with something to say: a score and a line.
eligible as (
  select sr.*
  from {{ ref('scenario_reasons') }} as sr
  where sr.score > 0
    and exists (select 1 from lines as l where l.driver_id = sr.driver_id and l.scenario = sr.scenario)
),

reason_pick as (
  select driver_id, reason
  from (select distinct driver_id, reason from eligible)
  qualify row_number() over (partition by driver_id order by rand()) = 1
),

-- Smallest of exponential draws with rate w, per group: a pick weighted by w.
scenario_pick as (
  select sr.driver_id, sr.scenario, sr.reason, sr.note, sr.score
  from eligible as sr
  join reason_pick using (driver_id, reason)
  qualify row_number() over (partition by sr.driver_id order by -ln(1 - rand()) / sr.score) = 1
)

select l.driver_name, l.scenario, sp.reason, sp.note, round(sp.score, 3) as score, l.line, l.years_since
from lines as l
join scenario_pick as sp using (driver_id, scenario)
qualify row_number() over (partition by l.driver_id order by -ln(1 - rand()) / l.weight) = 1
order by l.driver_name
