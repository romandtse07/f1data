{{ config(severity='warn', meta={'dimension': 'accuracy'}) }}
-- Races where too many cars start a lap in another place than OpenF1's running order has them.
select session_key, places_checked, wrong_place_share
from {{ ref('place_order_quality') }}
where wrong_place_share > {{ var('places_max_wrong_share') }}
