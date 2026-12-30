{{ config(severity='warn') }}
-- Cars whose changes of place don't lead from the grid to the classification. No change is made from
-- the classification, so this is a real check: a penalty we don't have, or timing data that is off.
select session_key, meeting_name, year, name_acronym, grid_position, finish_position, net_unexplained
from {{ ref('race_ledger') }}
where net_unexplained != 0
