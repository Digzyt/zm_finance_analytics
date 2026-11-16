{{ config(materialized='view', tags=['staging', 'reference']) }}

-- =============================================================================
-- stg_elimination_journal
--
-- Elimination journal. Intercompany eliminations, as journal lines. Each one removes something the group reports twice.
--
-- Behind `reference_source()` so the same model reads either the app's table
-- (the default) or the historical seed under
-- `--vars 'reference_source: seed'`. Exactly the seed's 11 columns, in the
-- seed's names: nothing downstream should care which route ran.
--
-- Natural key: journal_id + statement_line_code. No two live rows may share it -- a partial unique index
-- in `intake` enforces that, because a duplicate fans the join out and
-- double-counts.
-- =============================================================================

{{ reference_source('elimination_journal', [
    'journal_id',
    'period',
    'journal_description',
    'elimination_type',
    'entity_scope',
    'statement_line_code',
    'statement_type',
    'debit_kes',
    'credit_kes',
    'posted',
    'notes',
]) }}
