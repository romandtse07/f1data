-- One "if" line per driver for next_race: one way to combine scenario_reasons (an app may do
-- otherwise). Each driver draws one reason at random, then a line weighted by crofty_lines.weight
-- (how long since) times that reason's score (how plausible), so a long shot's rarity can't carry
-- it alone: either reason guards that by itself (a backmarker win scores 0 for tier, near 0 for
-- odds). next_race is the next round on the calendar; to replay a past one as if before it,
-- build with
--   dbt build --select next_race+ --vars "{crofty_if_race: '2024/13'}"
-- then compile and run this (target/compiled/f1data/analyses/history/crofty_ifs.sql).
with reason_pick as (
  select driver_id, reason
  from (select distinct driver_id, reason from {{ ref('scenario_reasons') }})
  qualify row_number() over (partition by driver_id order by rand()) = 1
)

select l.driver_name, l.scenario, rp.reason, sr.note, round(sr.score, 3) as score, l.line, l.years_since
from {{ ref('crofty_lines') }} as l
join reason_pick as rp on rp.driver_id = l.driver_id
join {{ ref('scenario_reasons') }} as sr
  on sr.race_seq = l.race_seq and sr.scenario = l.scenario and sr.driver_id = l.driver_id and sr.reason = rp.reason
where l.scenario is not null and l.weight * sr.score > 0
-- Smallest of exponential draws with rate weight x score, per driver: a pick weighted by it.
qualify row_number() over (partition by l.driver_id order by -ln(1 - rand()) / (l.weight * sr.score)) = 1
order by l.driver_name
