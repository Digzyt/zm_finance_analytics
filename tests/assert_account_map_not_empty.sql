-- An empty account map unmaps every account at once. Nothing errors: the SCI
-- and SFP simply come out with no rows, and `assert_no_unmapped_accounts`
-- warns once per account rather than saying what actually happened.
--
-- Since 28 October 2026 the map is written by the tb_intake app rather than
-- loaded from a seed, so "the CSV was not committed" is no longer the failure
-- mode -- but a truncate, a failed import, a soft-delete run, or the app
-- pointing at the wrong schema would all look exactly like this.
--
-- Fails (returns a row) when the active map has no rows at all.

select count(*) as mapped_rows
from {{ ref('stg_account_map') }}
having count(*) = 0
