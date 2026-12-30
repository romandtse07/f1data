{{ config(meta={'dimension': 'completeness'}) }}
-- Races that were stopped but have no red flag in neutralisations: race control has changed how it
-- announces one before (2026). Told by its other messages, and by a lap that took the field over
-- stopped_lap_s, which needs no message.
with stopped as (
  -- Not one after the chequered flag, which stops nothing.
  select session_key, 'message' as evidence
  from {{ ref('stg_openf1__race_control') }}
  group by session_key
  having min(if(message = 'SESSION ABORTED' or starts_with(message, 'RACE WILL RESUME AT'), date, null))
    < coalesce(min(if(flag = 'CHEQUERED', date, null)), timestamp '9999-01-01')
  union distinct
  select session_key, 'lap'
  from {{ ref('stg_openf1__laps') }}
  group by session_key, lap_number
  having approx_quantiles(lap_duration, 2)[offset(1)] > {{ var('stopped_lap_s') }}
)

select st.session_key, string_agg(distinct st.evidence) as evidence
from stopped as st
join {{ ref('stg_openf1__sessions') }} as s using (session_key)
where s.session_type = 'Race'
  and not exists (
    select 1 from {{ ref('neutralisations') }} as n
    where n.session_key = st.session_key and n.neutralisation_type = 'red_flag'
  )
group by 1
