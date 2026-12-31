-- One car on another's tail for battle_min_laps laps or more, for the place: within close_gap_s
-- of the car ahead, on the same lap, for at least battle_min_share of each lap. Laps with a stop,
-- a neutralisation or the start don't count and break one off.
with laps as (
  select
    l.session_key,
    l.driver_number,
    l.lap_number,
    l.date_start,
    -- A lap with no time ends where the next begins.
    coalesce(
      timestamp_add(l.date_start, interval cast(l.lap_duration * 1000 as int64) millisecond),
      if(lead(l.lap_number) over w = l.lap_number + 1, lead(l.date_start) over w, null)
    ) as date_end,
    -- The last on record, which a car may have stopped on, and the last it completed.
    max(l.lap_number) over (partition by l.session_key, l.driver_number) as last_lap,
    e.last_lap as last_completed_lap
  from {{ ref('stg_openf1__laps') }} as l
  left join {{ ref('race_ends') }} as e using (session_key, driver_number)
  window w as (partition by l.session_key, l.driver_number order by l.lap_number)
),

points as (
  select session_key, driver_number, lap_number, count(*) as segments
  from {{ ref('track_crossings') }}
  where lap_number is not null
  group by 1, 2, 3
),

close_laps as (
  select
    g.session_key,
    g.meeting_key,
    g.driver_number as chaser_driver_number,
    g.ahead_driver_number as defender_driver_number,
    g.lap_number,
    min(g.gap_s) as min_gap_s,
    avg(g.gap_s) as avg_gap_s,
    -- In a train the defender can be chasing a car itself, and the chaser be chased.
    countif(g.train_position > 2) / count(*) as defender_chasing_share,
    countif(g.train_size > g.train_position) / count(*) as chaser_chased_share,
    avg(g.train_size) as avg_train_size
  from {{ ref('gaps_ahead') }} as g
  join points as p using (session_key, driver_number, lap_number)
  join laps as l using (session_key, driver_number, lap_number)
  join {{ ref('stg_openf1__sessions') }} as s on s.session_key = g.session_key and s.session_type = 'Race'
  where g.ahead_lap_number = g.lap_number
    and g.gap_s <= {{ var('close_gap_s') }}
    and g.lap_number > 1
    and l.date_end is not null
    and not exists (
      select 1 from {{ ref('neutralisations') }} as z
      where z.session_key = g.session_key
        and z.started_at <= l.date_end
        and (z.ended_at is null or z.ended_at >= l.date_start)
    )
    and not exists (
      select 1 from {{ ref('pit_visits') }} as v
      where v.session_key = g.session_key
        and v.driver_number in (g.driver_number, g.ahead_driver_number)
        and v.lane_in <= l.date_end
        and v.lane_out >= l.date_start
    )
  group by g.session_key, g.meeting_key, g.driver_number, g.ahead_driver_number, g.lap_number, p.segments
  having count(*) >= {{ var('battle_min_share') }} * p.segments
),

runs as (
  select
    session_key,
    meeting_key,
    chaser_driver_number,
    defender_driver_number,
    min(lap_number) as first_lap,
    max(lap_number) as last_lap,
    count(*) as laps,
    min(min_gap_s) as min_gap_s,
    avg(avg_gap_s) as avg_gap_s,
    avg(defender_chasing_share) as defender_chasing_share,
    avg(chaser_chased_share) as chaser_chased_share,
    avg(avg_train_size) as avg_train_size
  from (
    select
      *,
      lap_number - row_number() over (
        partition by session_key, chaser_driver_number, defender_driver_number order by lap_number
      ) as run
    from close_laps
  )
  group by session_key, meeting_key, chaser_driver_number, defender_driver_number, run
  having count(*) >= {{ var('battle_min_laps') }}
),

-- What happened by the end of the lap after its last. A battle can end on a lap with no time.
timed as (
  select
    r.*,
    f.date_start as started_at,
    e.date_end as ended_at,
    timestamp_add(coalesce(n.date_end, e.date_end), interval 5 second) as settled_by,
    e.last_lap as chaser_last_lap,
    coalesce(e.last_completed_lap, e.last_lap) as chaser_last_completed_lap,
    d.last_lap as defender_last_lap
  from runs as r
  join laps as f
    on f.session_key = r.session_key and f.driver_number = r.chaser_driver_number and f.lap_number = r.first_lap
  join laps as e
    on e.session_key = r.session_key and e.driver_number = r.chaser_driver_number and e.lap_number = r.last_lap
  left join laps as n
    on n.session_key = r.session_key and n.driver_number = r.chaser_driver_number and n.lap_number = r.last_lap + 1
  join (select distinct session_key, driver_number, last_lap from laps) as d
    on d.session_key = r.session_key and d.driver_number = r.defender_driver_number
),

-- Each car's first stop in the battle: the first of the two ended it.
stops as (
  select
    t.session_key,
    t.chaser_driver_number,
    t.defender_driver_number,
    t.first_lap,
    min(if(v.driver_number = t.chaser_driver_number, v.lane_in, null)) as chaser_in,
    min(if(v.driver_number = t.defender_driver_number, v.lane_in, null)) as defender_in
  from timed as t
  join {{ ref('pit_visits') }} as v
    on v.session_key = t.session_key
    and v.driver_number in (t.chaser_driver_number, t.defender_driver_number)
    and v.lane_in between t.started_at and t.settled_by
  group by 1, 2, 3, 4
),

results as (
  select session_key, driver_number, dnf
  from {{ ref('stg_openf1__session_result') }}
)

select
  t.session_key,
  t.meeting_key,
  t.chaser_driver_number,
  t.defender_driver_number,
  t.first_lap,
  t.last_lap,
  t.laps,
  t.started_at,
  t.ended_at,
  t.min_gap_s,
  t.avg_gap_s,
  t.defender_chasing_share,
  t.chaser_chased_share,
  t.avg_train_size,
  case
    when t.defender_chasing_share >= {{ var('train_min_share') }} and t.chaser_chased_share >= {{ var('train_min_share') }}
      then 'train_middle'
    when t.defender_chasing_share >= {{ var('train_min_share') }} then 'train_back'
    when t.chaser_chased_share >= {{ var('train_min_share') }} then 'train_front'
    else 'duel'
  end as battle_context,
  sc.compound as chaser_compound,
  sd.compound as defender_compound,
  sc.tyre_age as chaser_tyre_age,
  sd.tyre_age as defender_tyre_age,
  case
    when exists (
      select 1 from {{ ref('position_changes') }} as p
      where p.session_key = t.session_key
        and p.passing_driver_number = t.chaser_driver_number
        and p.passed_driver_number = t.defender_driver_number
        and p.changed_at between t.started_at and t.settled_by
        and p.reason = 'on_track'
    ) then 'passed'
    when (rc.dnf and t.chaser_last_lap <= t.last_lap + 1) or (rd.dnf and t.defender_last_lap <= t.last_lap + 1)
      then 'retired'
    when st.defender_in <= coalesce(st.chaser_in, st.defender_in) then 'defender_pitted'
    when st.chaser_in is not null then 'chaser_pitted'
    when exists (
      select 1 from {{ ref('neutralisations') }} as z
      where z.session_key = t.session_key and z.started_at between t.started_at and t.settled_by
    ) then 'neutralised'
    when t.last_lap >= t.chaser_last_completed_lap then 'finish'
    else 'broken_off'
  end as battle_outcome
from timed as t
left join stops as st using (session_key, chaser_driver_number, defender_driver_number, first_lap)
left join {{ ref('stint_laps') }} as sc
  on sc.session_key = t.session_key and sc.driver_number = t.chaser_driver_number and sc.lap_number = t.first_lap
left join {{ ref('stint_laps') }} as sd
  on sd.session_key = t.session_key and sd.driver_number = t.defender_driver_number and sd.lap_number = t.first_lap
left join results as rc on rc.session_key = t.session_key and rc.driver_number = t.chaser_driver_number
left join results as rd on rd.session_key = t.session_key and rd.driver_number = t.defender_driver_number
