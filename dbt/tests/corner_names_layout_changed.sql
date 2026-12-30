{#
  Warns for each MultiViewer layout year newer than the one a circuit's corner_names rows were
  checked against (their latest first_layout_year) whose corners differ from it: another count,
  label or direction. A renumbered circuit would otherwise keep names on the wrong corners.
  Re-check those rows: close them with last_layout_year and add rows for the new numbering.
  Warns rather than fails, so a new layout doesn't stop the build.
#}
{{ config(severity='warn', meta={'dimension': 'consistency'}) }}

with corners as (
  select
    circuit_key,
    layout_year,
    string_agg(concat(label, left(direction, 1)), ' ' order by segment) as corners
  from {{ source('track', 'segments') }}
  where method = '{{ var('centerline_method') }}'
    and kind = 'corner'
    -- One meeting per layout year: every meeting of a layout year has the same corners.
    and meeting_key in (
      select min(meeting_key)
      from {{ source('track', 'segments') }}
      group by circuit_key, layout_year
    )
  group by 1, 2
),

checked as (
  select circuit_key, max(first_layout_year) as layout_year
  from {{ ref('corner_names') }}
  group by 1
)

select
  n.circuit_key,
  c.layout_year as checked_layout_year,
  n.layout_year as new_layout_year,
  o.corners as checked_corners,
  n.corners as new_corners
from checked as c
inner join corners as o using (circuit_key, layout_year)
inner join corners as n
  on n.circuit_key = c.circuit_key
  and n.layout_year > c.layout_year
where n.corners != o.corners
