{#
  ensure_build_role_owns_objects — keep every warehouse object owned by the
  shared build role, whoever runs the build. Called from on-run-start and
  on-run-end in dbt_project.yml.

  Why. In Postgres only an object's owner (or an admin) can replace or drop it,
  and dbt replaces tables and views on every run. The project is built through
  the shared role `dbt_build` (`role: dbt_build` in each person's profile) so
  that any member, and the scheduled job, can rebuild everything. A build run
  WITHOUT that profile line creates objects owned by the person's own login,
  and from then on nobody else can rebuild them ("must be owner of ..."). That
  happened in November 2026: 52 objects ended up owned by one personal login.

  What it does. Any table, view or materialized view in the project's schemas
  that is owned by the login running this build is handed to the build role.
  Only the owner may change an owner, so this reassigns exactly what the
  current login is allowed to reassign: a build under the right role finds
  nothing to do, and a build under a personal login gives back both what it
  inherited and what it has just created. It runs at the start (to repair what
  an earlier build left behind) and at the end (to hand back what this run
  created). The schemas themselves are handed over too when the current login
  owns them.

  Skipped when the login is not a member of the build role (it could not hand
  anything to it), and on adapters other than Postgres (Fabric manages
  ownership through workspace roles instead).
#}
{% macro ensure_build_role_owns_objects() %}
  {% if execute %}
    {% do adapter.dispatch('ensure_build_role_owns_objects', 'zamara_finance')() %}
  {% endif %}
{% endmacro %}


{% macro default__ensure_build_role_owns_objects() %}
  {# nothing to do: ownership is managed by the platform, not per object #}
{% endmacro %}


{% macro postgres__ensure_build_role_owns_objects() %}
  {% set role = var('build_role', 'dbt_build') %}
  {% set prefix = var('schema_prefix', '') %}
  {% set schemas = [] %}
  {% for s in ['staging', 'intermediate', 'core', 'subsidiary', 'consolidation',
               'data_quality', 'ref', 'bronze_source', 'snapshots'] %}
    {% do schemas.append("'" ~ prefix ~ s ~ "'") %}
  {% endfor %}

  {% set sql %}
    do $$
    declare
      r record;
      moved integer := 0;
    begin
      if current_user = '{{ role }}'
         or not pg_has_role(current_user, '{{ role }}', 'member') then
        return;
      end if;
      for r in
        select n.nspname, c.relname, c.relkind
        from pg_class c
        join pg_namespace n on n.oid = c.relnamespace
        where n.nspname in ({{ schemas | join(', ') }})
          and c.relkind in ('r', 'v', 'm', 'p')
          and c.relowner = (select oid from pg_roles where rolname = current_user)
      loop
        execute format('alter %s %I.%I owner to {{ role }}',
                       case r.relkind when 'v' then 'view'
                                      when 'm' then 'materialized view'
                                      else 'table' end,
                       r.nspname, r.relname);
        moved := moved + 1;
      end loop;
      for r in
        select nspname from pg_namespace
        where nspname in ({{ schemas | join(', ') }})
          and nspowner = (select oid from pg_roles where rolname = current_user)
      loop
        execute format('alter schema %I owner to {{ role }}', r.nspname);
        moved := moved + 1;
      end loop;
      if moved > 0 then
        raise notice 'ensure_build_role_owns_objects: handed % object(s) owned by % to {{ role }}',
                     moved, current_user;
      end if;
    end $$;
  {% endset %}
  {% do run_query(sql) %}
  {% do run_query('commit') %}
{% endmacro %}
