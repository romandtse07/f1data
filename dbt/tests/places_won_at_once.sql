{{ config(severity='warn', meta={'dimension': 'accuracy'}) }}
-- A car that passed places_won_at_once cars or more on track at the same instant, after lap 1. Nobody
-- does: it is the feed, or a car we don't know was in the pit lane.
select session_key, changed_at, passing_driver_number, count(*) as places
from {{ ref('position_changes') }}
where reason = 'on_track' and sub_reason != 'lap_1' and source = 'feed'
group by 1, 2, 3
having places >= {{ var('places_won_at_once') }}
