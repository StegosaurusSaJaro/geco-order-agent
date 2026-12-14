create or replace function public.valid_picked_items(p_items text[])
returns boolean
language sql
immutable
security invoker
set search_path = pg_catalog, public, pg_temp
as $$
  select
    p_items is null
    or (
      array_ndims(p_items) = 1
      and not exists (
        select 1
        from unnest(p_items) as item
        where item is null
           or item !~ '\S'
           or char_length(item) > 200
      )
    );
$$;

revoke all on function public.valid_picked_items(text[]) from public, anon, authenticated;
grant execute on function public.valid_picked_items(text[]) to service_role;

create table public.goals (
  id bigint generated always as identity primary key,
  kind text not null check (kind in ('question', 'goal', 'opening', 'supplier_order', 'finished')),
  staff_text text check (char_length(staff_text) between 1 and 1000 and staff_text ~ '\S'),
  suggested_question text check (char_length(suggested_question) <= 120),
  picked_items text[] check (cardinality(picked_items) <= 20),
  reply text,
  reply_view jsonb,
  goal_id bigint references public.goals(id),
  created_at timestamptz not null default now(),
  picked_up_at timestamptz,
  answered_at timestamptz,
  finished_at timestamptz,
  check ((kind in ('question', 'goal')) = (staff_text is not null)),
  check ((kind = 'goal') = (coalesce(cardinality(picked_items), 0) > 0)),
  check (public.valid_picked_items(picked_items))
);

create table public.jobs (
  id bigint generated always as identity primary key,
  goal_id bigint not null references public.goals(id),
  agent text not null check (char_length(agent) <= 40),
  task text not null check (char_length(task) <= 60),
  reason text not null check (char_length(reason) <= 300),
  waits_for bigint references public.jobs(id),
  status text not null default 'queued' check (status in ('queued', 'running', 'completed', 'failed')),
  result jsonb,
  check (waits_for < id)
);

create table public.agent_actions (
  id bigint generated always as identity primary key,
  agent text not null check (char_length(agent) <= 40),
  action text not null check (char_length(action) <= 200),
  reason text not null check (char_length(reason) <= 300),
  result text not null check (char_length(result) <= 40),
  created_at timestamptz not null default now()
);

create table public.team_settings (
  singleton boolean primary key default true check (singleton),
  agents_paused boolean not null default false
);

insert into public.team_settings default values;

create index idx_goals_goal_id on public.goals(goal_id);
create index idx_jobs_goal_id on public.jobs(goal_id);
create index idx_jobs_waits_for on public.jobs(waits_for);

alter table public.goals enable row level security;
alter table public.jobs enable row level security;
alter table public.agent_actions enable row level security;
alter table public.team_settings enable row level security;

create policy authenticated_select_goals on public.goals for select to authenticated using (true);
create policy authenticated_select_jobs on public.jobs for select to authenticated using (true);
create policy authenticated_select_agent_actions on public.agent_actions for select to authenticated using (true);
create policy authenticated_select_team_settings on public.team_settings for select to authenticated using (true);

revoke all on public.goals, public.jobs, public.agent_actions from public, anon, authenticated;
revoke all on public.team_settings from public, anon, authenticated, service_role;
revoke all on sequence public.goals_id_seq, public.jobs_id_seq, public.agent_actions_id_seq
  from public, anon, authenticated;
grant select on public.goals, public.jobs, public.agent_actions, public.team_settings to authenticated;
grant all on public.goals, public.jobs, public.agent_actions to service_role;
grant select on public.team_settings to service_role;
grant usage, select on sequence public.goals_id_seq, public.jobs_id_seq, public.agent_actions_id_seq
  to service_role;

create or replace function public.create_goal(
  p_kind text,
  p_staff_text text,
  p_suggested_question text default null,
  p_picked_items text[] default null
)
returns bigint
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  v_goal_id bigint;
  v_staff_text text;
  v_suggested_question text;
  v_picked_items text[];
begin
  if auth.uid() is null then
    raise exception using errcode = '42501', message = 'sign-in required to create a goal';
  end if;

  if p_kind is null or p_kind not in ('question', 'goal') then
    raise exception using errcode = '22023', message = 'invalid goal kind';
  end if;

  if p_kind = 'goal' then
    perform pg_advisory_xact_lock_shared(hashtext('team_settings:agents_paused'));
    if (select agents_paused from public.team_settings) then
      raise exception using errcode = '55000', message = 'agents are paused';
    end if;
  end if;

  v_staff_text := regexp_replace(p_staff_text, '^\s+|\s+$', '', 'g');
  v_suggested_question := regexp_replace(p_suggested_question, '^\s+|\s+$', '', 'g');

  if p_picked_items is not null and array_ndims(p_picked_items) = 1 then
    select array_agg(regexp_replace(item, '^\s+|\s+$', '', 'g') order by ord)
    into v_picked_items
    from unnest(p_picked_items) with ordinality as t(item, ord);
  else
    v_picked_items := p_picked_items;
  end if;

  insert into public.goals (kind, staff_text, suggested_question, picked_items)
  values (p_kind, v_staff_text, v_suggested_question, v_picked_items)
  returning id into v_goal_id;

  return v_goal_id;
end;
$$;

create or replace function public.claim_next_job()
returns setof public.jobs
language plpgsql
security invoker
set search_path = pg_catalog, public, pg_temp
as $$
begin
  perform pg_advisory_xact_lock_shared(hashtext('team_settings:agents_paused'));

  if (select agents_paused from public.team_settings) then
    return;
  end if;

  return query
  update public.jobs
  set status = 'running'
  where id = (
    select j.id
    from public.jobs j
    where j.status = 'queued'
      and not exists (
        select 1 from public.jobs w where w.id = j.waits_for and w.status <> 'completed'
      )
    order by j.id
    limit 1
    for update skip locked
  )
  returning *;
end;
$$;

create or replace function public.set_agents_paused(p_paused boolean)
returns boolean
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
begin
  if auth.uid() is null then
    raise exception using errcode = '42501', message = 'sign-in required to pause agents';
  end if;

  perform pg_advisory_xact_lock(hashtext('team_settings:agents_paused'));

  update public.team_settings set agents_paused = p_paused where singleton;

  return p_paused;
end;
$$;

revoke all on function public.create_goal(text, text, text, text[]) from public, anon, service_role;
grant execute on function public.create_goal(text, text, text, text[]) to authenticated;
revoke all on function public.claim_next_job() from public, anon, authenticated;
grant execute on function public.claim_next_job() to service_role;
revoke all on function public.set_agents_paused(boolean) from public, anon, service_role;
grant execute on function public.set_agents_paused(boolean) to authenticated;

alter publication supabase_realtime
  add table public.goals, public.jobs, public.agent_actions, public.team_settings;
