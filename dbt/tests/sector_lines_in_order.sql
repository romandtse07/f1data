{{ config(meta={'dimension': 'validity'}) }}
-- Meetings whose sector lines aren't in lap order between the start and the end of the lap.
select meeting_key, sector, start_m, end_m, lap_length_m
from {{ ref('sector_lines') }}
where start_m >= end_m or start_m < 0 or end_m > lap_length_m
