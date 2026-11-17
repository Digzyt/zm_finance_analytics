{#
    reference_source(name, columns)

    The one contract every reference dataset is read through, so no downstream
    model cares which route ran.

      intake  intake.<name>, written by the tb_intake app's Reference data
              screens. THE SOURCE OF TRUTH since migration 0004. Soft-deleted
              rows are filtered here, so a delete in the app removes the row
              from the model without removing its history from the database.
      seed    seeds/reference/<name>.csv, the historical snapshot. Kept so
              `--vars 'reference_source: seed'` reproduces the pre-cutover
              build exactly, which is how the cutover is proven rather than
              asserted.

    `columns` is the seed's column list, in the seed's names and the seed's
    order. Both branches select exactly it: a `stg_` model that read the
    administrative columns -- row_id, created_by, deleted_at -- would leak the
    application's bookkeeping into the warehouse and make the two routes
    different shapes, which is the one thing this macro exists to prevent.

    The switch is one var for all fourteen datasets rather than one each.
    Mixing routes within a build is not a thing anyone wants: it would mean
    half the reference data came from the app and half from a months-old CSV,
    and the totals would be explicable only by reading the invocation.

    See also stg_account_map, which does the same job with its own var
    (`account_map_source`) because it moved first and its contract is already
    relied on.

    ONE TRAP. dbt's partial parsing caches which branch this macro took, so
    after a run with `--vars 'reference_source: seed'` the next parse can
    still report the seed route even with no vars set -- the manifest says
    `seed.zamara_finance.entity` while the deployed view reads
    `intake.entity`. Compare the two routes with `--no-partial-parse`, and
    trust `pg_get_viewdef` over the manifest if they ever disagree.
#}

{% macro reference_source(name, columns) %}

{%- set cols = columns | join(',\n    ') -%}

{% if var('reference_source', 'intake') == 'intake' %}

select
    {{ cols }}
from {{ source('intake', name) }}
where deleted_at is null

{% else %}

select
    {{ cols }}
from {{ ref(name) }}

{% endif %}

{% endmacro %}
