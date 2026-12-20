create table public.knowledge_log (
  id bigint generated always as identity primary key,
  entry_id bigint not null references public.knowledge_entries(id),
  action text not null check (action in ('save', 'confirm', 'undo', 'replace')),
  actor text not null,
  at timestamptz not null default now(),
  details jsonb not null default '{}'::jsonb
);

create index knowledge_log_at_idx on public.knowledge_log (at desc, id desc);
create index knowledge_log_entry_id_idx on public.knowledge_log (entry_id);

alter table public.knowledge_log enable row level security;
create policy authenticated_select_knowledge_log on public.knowledge_log for select to authenticated using (true);

revoke all on public.knowledge_log from public, anon, authenticated;
revoke all on sequence public.knowledge_log_id_seq from public, anon, authenticated;
grant select on public.knowledge_log to authenticated;
grant all on public.knowledge_log to service_role;
grant usage, select on sequence public.knowledge_log_id_seq to service_role;

create or replace function public.log_knowledge_change()
returns trigger
language plpgsql
security invoker
set search_path = pg_catalog, public, pg_temp
as $$
declare
  v_actor text := coalesce(auth.uid()::text, 'system');
begin
  if tg_op = 'INSERT' then
    insert into public.knowledge_log (entry_id, action, actor, details)
    values (
      new.id,
      'save',
      case when new.source like 'staff_answer:%' then 'curator' else v_actor end,
      jsonb_build_object('source', new.source, 'topic', new.topic, 'status', new.status)
    );
    return new;
  end if;

  if new.status = 'approved' and old.status <> 'approved' then
    insert into public.knowledge_log (entry_id, action, actor)
    values (new.id, 'confirm', coalesce(new.approved_by::text, v_actor));
  end if;

  if new.status = 'undone' and old.status <> 'undone' then
    insert into public.knowledge_log (entry_id, action, actor, details)
    values (new.id, 'undo', v_actor, jsonb_build_object('previous_status', old.status));
  end if;

  if new.replaced_by is distinct from old.replaced_by then
    insert into public.knowledge_log (entry_id, action, actor, details)
    values (new.id, 'replace', v_actor, jsonb_build_object('replaced_by', new.replaced_by, 'previous', old.replaced_by));
  end if;

  return new;
end;
$$;

revoke all on function public.log_knowledge_change() from public, anon, authenticated;

create trigger knowledge_entries_log
after insert or update on public.knowledge_entries
for each row execute function public.log_knowledge_change();

