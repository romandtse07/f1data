{{ config(severity='warn', meta={'dimension': 'consistency'}) }}
-- Races with too many pairs of cars in the wrong order, once position_changes is played back from the
-- grid, to trust their changes.
select session_key, pairs_checked, wrong_order_share
from {{ ref('place_order_quality') }}
where wrong_order_share > {{ var('replay_max_wrong_share') }}
