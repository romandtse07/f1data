-- Every FIA season document, classified from its title (bronze.fia__document_index), placed at
-- its OpenF1 meeting and, where the title names one session, that session.
with documents as (
  select
    *,
    year as season,
    -- Compared without accents or case ("SÃO PAULO"); "- Right of Review" dropped, testing as OpenF1 names it.
    case
      when regexp_contains(lower(event), r'test') then 'pre season testing'
      else trim(regexp_replace(regexp_replace(
        lower(regexp_replace(normalize(event, NFD), r'\p{M}', '')),
        r'\s*-\s*right of review$', ''), r'[^a-z0-9]+', ' '))
    end as event_key
  from {{ source('fia', 'document_index') }}
),

meetings as (
  select
    *,
    trim(regexp_replace(lower(regexp_replace(normalize(meeting_name, NFD), r'\p{M}', '')), r'[^a-z0-9]+', ' '))
      as meeting_key_name
  from {{ ref('stg_openf1__meetings') }}
),

-- A meeting of the season whose name is the event's, or its first words ("Barcelona" for
-- "Barcelona-Catalunya Grand Prix"); of two (2026 has two "Bahrain Grand Prix"), the one
-- that starts nearest the document's publish time.
placed as (
  select
    d.document,
    m.meeting_key
  from documents as d
  join meetings as m
    on m.year = d.season
    and (
      m.meeting_key_name = d.event_key
      or starts_with(d.event_key, regexp_replace(m.meeting_key_name, r' grand prix$', '') || ' ')
    )
  qualify row_number() over (
    partition by d.document
    order by m.meeting_key_name = d.event_key desc, abs(timestamp_diff(d.published, m.date_start, second))
  ) = 1
)

select
  d.document,
  d.season,
  d.event,
  p.meeting_key,
  s.session_key,
  d.published,
  d.doc_number,
  d.title,
  d.category,
  d.kind,
  d.offence,
  d.session,
  d.car,
  d.cars,
  d.subject,
  d.version,
  d.corrected,
  d.source_url
from documents as d
left join placed as p using (document)
left join {{ ref('stg_openf1__sessions') }} as s
  on s.meeting_key = p.meeting_key and s.session_name = d.session
