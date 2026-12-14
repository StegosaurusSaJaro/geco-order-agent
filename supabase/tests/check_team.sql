do $$
declare
  v_count bigint;
  v_role record;
  v_goal_id bigint;
  v_job_id bigint;
begin
  select count(*) into v_count from public.team_settings where not agents_paused;
  if v_count <> 1 then
    raise exception 'Expected exactly one unpaused team_settings row, got %', v_count;
  end if;

  select count(*) into v_count
  from pg_publication_tables
  where pubname = 'supabase_realtime'
    and schemaname = 'public'
    and tablename in ('goals', 'jobs', 'agent_actions', 'team_settings');
  if v_count <> 4 then
    raise exception 'Expected 4 team tables in supabase_realtime, got %', v_count;
  end if;

  for v_role in
    select *
    from (values
      ('anon', false, false),
      ('authenticated', true, false),
      ('service_role', false, true)
    ) as roles(name, staff_allowed, bot_allowed)
  loop
    if has_function_privilege(v_role.name, 'public.create_goal(text, text, text, text[])', 'EXECUTE') <> v_role.staff_allowed
      or has_function_privilege(v_role.name, 'public.set_agents_paused(boolean)', 'EXECUTE') <> v_role.staff_allowed
      or has_function_privilege(v_role.name, 'public.claim_next_job()', 'EXECUTE') <> v_role.bot_allowed then
      raise exception 'Unexpected team function privileges for %', v_role.name;
    end if;
  end loop;

  if has_table_privilege('service_role', 'public.team_settings', 'UPDATE, DELETE, TRUNCATE, INSERT') then
    raise exception 'service_role can write team_settings directly';
  end if;

  select count(*) into v_count
  from pg_proc p
  join pg_namespace n on n.oid = p.pronamespace
  where n.nspname = 'public'
    and p.proname in ('create_goal', 'set_agents_paused')
    and p.prosecdef
    and p.proconfig = array['search_path=pg_catalog, public, pg_temp'];
  if v_count <> 2 then
    raise exception 'Expected both security definer team functions to pin search_path, got %', v_count;
  end if;

  begin
    insert into public.team_settings default values;
    raise exception 'Expected a second team_settings row to be refused';
  exception
    when unique_violation then
      null;
  end;

  begin
    insert into public.goals (kind, staff_text, picked_items)
    values ('goal', 'Do all', array['restock'])
    returning id into v_goal_id;

    insert into public.jobs (goal_id, agent, task, reason)
    values (v_goal_id, 'restock', 'check_job', 'check')
    returning id into v_job_id;

    select count(*) into v_count from public.claim_next_job() where id = v_job_id and status = 'running';
    if v_count <> 1 then
      raise exception 'Expected claim_next_job to claim the queued job';
    end if;

    select count(*) into v_count from public.claim_next_job();
    if v_count <> 0 then
      raise exception 'Expected no second claim, got % rows', v_count;
    end if;

    raise exception using errcode = 'P9999', message = 'rollback team test writes';
  exception
    when sqlstate 'P9999' then
      null;
  end;
end
$$;
