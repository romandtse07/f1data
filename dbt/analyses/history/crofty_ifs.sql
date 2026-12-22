-- One "if" line per driver for next_race, picked at random by crofty_lines.weight. next_race is
-- the next round on the calendar; to replay a past one as if before it, build with
--   dbt build --select next_race+ --vars "{crofty_if_race: '2024/13'}"
-- then compile and run this (target/compiled/f1data/analyses/history/crofty_ifs.sql).
select driver_name, scenario, line, years_since
from {{ ref('crofty_lines') }}
where scenario is not null and weight > 0
-- Smallest of exponential draws with rate weight, per driver: a pick weighted by it.
qualify row_number() over (partition by driver_name order by -ln(1 - rand()) / weight) = 1
order by driver_name
