-- The "if X wins..." lines for next_race: each driver's best few, by years_since. next_race is
-- the next round on the calendar; to replay a past one as if before it, build with
--   dbt build --select next_race+ --vars "{crofty_if_race: '2024/13'}"
-- then compile and run this (target/compiled/f1data/analyses/history/crofty_ifs.sql).
select driver_name, scenario, line, years_since
from {{ ref('crofty_lines') }}
where scenario is not null and not is_own_record
qualify row_number() over (partition by driver_name order by years_since desc) <= 3
order by years_since desc
