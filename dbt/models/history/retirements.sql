-- Every DNF since 2023 with its cause from Formula1.com's race report. A report belongs to the
-- season's last race on or before the day it was published, and none if that race is over two days
-- older: its own results aren't loaded yet, and it mustn't land on the race before. Drivers match on family name, as any
-- word of the name the report prints ("Zhou Guanyu", accents or not).
with report_rows as (
  select
    *,
    split(lower(regexp_replace(normalize(driver, NFD), r'\pM', '')), ' ') as name_words
  from {{ source('formula1', 'retirements') }}
),

reports as (
  select
    rr.report,
    ra.race_seq
  from (select distinct report, year, published from report_rows) as rr
  join {{ ref('races') }} as ra
    on ra.season = rr.year
    and ra.race_date between date_sub(date(rr.published), interval 2 day) and date(rr.published)
  qualify row_number() over (partition by rr.report order by ra.race_date desc) = 1
),

dnfs as (
  select
    *,
    array_reverse(split(lower(regexp_replace(normalize(driver_name, NFD), r'\pM', '')), ' '))[offset(0)] as family_name
  from {{ ref('driver_race') }}
  where is_dnf and season >= 2023
)

select
  d.race_seq,
  s.session_key,
  n.car_number as driver_number,
  d.season,
  d.round,
  d.race_date,
  d.circuit_id,
  d.driver_id,
  d.driver_name,
  d.constructor_id,
  d.laps,
  re.report is not null as has_report,
  rr.category,
  rr.certainty,
  rr.cause,
  rr.quote,
  rr.quote_in_report,
  rr.url
from dnfs as d
left join {{ ref('stg_openf1__sessions') }} as s
  on s.session_name = 'Race' and abs(date_diff(d.race_date, date(s.date_start), day)) <= 1
left join {{ ref('stg_jolpica__results') }} as n
  on n.season = d.season and n.round = d.round and n.driver_id = d.driver_id
left join reports as re on re.race_seq = d.race_seq
left join report_rows as rr on rr.report = re.report and d.family_name in unnest(rr.name_words)
