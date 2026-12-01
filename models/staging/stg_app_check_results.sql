{{
  config(
    materialized = 'view',
    tags = ['staging', 'intake', 'data_quality']
  )
}}

-- =============================================================================
-- stg_app_check_results — the tb_intake app's upload checks (H1-H9 hard,
-- S1-S9 soft) for every ACTIVE monthly pack, mapped to the warehouse control
-- each one evidences.
--
-- The app validates every pack as it is uploaded and stores each result in
-- intake.tb_validation_result. Until December 2026 the controls those checks
-- answer (C-01 period, C-02 layout, C-03 continuity, C-04 code uniqueness,
-- C-06 landing, C-09 netted column, C-19 rates) were carried in
-- dq_external_results, typed in by hand from the old reseed scripts and frozen
-- at June / July. Reading the app's own results makes them current on every
-- build, and puts the app's exceptions on the same path as every other check:
-- dq_test_failures, the Power BI Data Quality page, and the alert emails.
--
-- The mapping is seeds/reference/dq_app_check_map.csv, by what each check
-- tests rather than by the app's own control label. Four app checks are not
-- mapped because a warehouse control already tests the same thing on the
-- warehouse side (H3 and C-18 rates present, S1 and C-05 TB foots, S3 and
-- C-20 unmapped accounts), and S6 (the pack's own KES consolidated column
-- foots) is a client-side defect with no control of its own yet.
--
-- Grain: one row per (period, app check, entity); 'pack' where a check is
-- pack-wide. 'na' results are dropped: nothing was tested. Should a check
-- report the same entity twice, the failing row is kept.
--
-- Rejected packs never reach this table: a pack that fails a hard check is not
-- landed, so its results are not stored (raised with the app owner).
-- =============================================================================

with active_uploads as (
    select upload_id
    from {{ source('intake', 'tb_upload') }}
    where status = 'active'
),

results as (
    select
        {{ zamara_finance.year_month_string('v.period') }}            as period,
        v.check_id,
        coalesce(v.entity_code, 'pack')                              as entity,
        v.severity,
        v.status,
        v.message,
        v.affected_count,
        v.value,
        v.upload_id,
        v.evaluated_at,
        row_number() over (
            partition by v.period, v.check_id, coalesce(v.entity_code, 'pack')
            order by case when v.status = 'fail' then 0 else 1 end, v.evaluated_at desc
        )                                                            as pick
    from {{ source('intake', 'tb_validation_result') }} v
    join active_uploads u on u.upload_id = v.upload_id
    where v.status in ('pass', 'fail')
)

select
    r.period,
    m.test_id,
    r.check_id,
    m.check_title,
    r.entity,
    r.severity                                                       as app_severity,
    r.status,
    r.message,
    r.affected_count,
    r.value,
    r.upload_id,
    r.evaluated_at
from results r
join {{ ref('dq_app_check_map') }} m on m.check_id = r.check_id
where r.pick = 1
