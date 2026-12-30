{{ config(severity='warn', meta={'dimension': 'completeness'}) }}
-- Races where OpenF1 is missing too many pit stops, told by the out-laps without one (pit_stops
-- estimates them). It has none at all before openf1_pit_from, which is known.
select
  p.session_key,
  countif(p.is_estimated) as missing,
  count(*) as stops
from {{ ref('pit_stops') }} as p
join {{ ref('stg_openf1__sessions') }} as s using (session_key)
where s.session_type = 'Race'
  and date(s.date_start) >= '{{ var('openf1_pit_from') }}'
group by 1
having missing > {{ var('pit_max_missing_share') }} * stops
