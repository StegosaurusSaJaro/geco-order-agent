create or replace function public.settle_answers(
  p_keep_id bigint,
  p_other_id bigint,
  p_mode text,
  p_keep_status text default null,
  p_other_status text default null,
  p_keep_answer text default null,
  p_other_answer text default null
)
returns text
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  v_staff_id uuid := auth.uid();
  v_keep public.knowledge_entries%rowtype;
  v_other public.knowledge_entries%rowtype;
  v_moved_ids bigint[];
begin
  if v_staff_id is null then
    raise exception using errcode = '42501', message = 'sign-in required to settle answers';
  end if;

  if p_keep_id is null or p_other_id is null or p_keep_id = p_other_id then
    raise exception using errcode = '22023', message = 'invalid answer pair';
  end if;

  if coalesce(p_mode, '') not in ('keep', 'still_correct') then
    raise exception using errcode = '22023', message = 'invalid settle mode';
  end if;

  perform 1
  from public.knowledge_entries
  where id in (p_keep_id, p_other_id)
  order by id
  for update;

  select * into v_keep
  from public.knowledge_entries
  where id = p_keep_id;

  if not found then
    raise exception using errcode = '22023', message = 'answer not found';
  end if;

  select * into v_other
  from public.knowledge_entries
  where id = p_other_id;

  if not found then
    raise exception using errcode = '22023', message = 'answer not found';
  end if;

  delete from public.knowledge_links
  where kind = 'conflicts_with'
    and ((from_id = p_keep_id and to_id = p_other_id)
      or (from_id = p_other_id and to_id = p_keep_id));

  if not found then
    return 'handled';
  end if;

  if (p_keep_status is not null and v_keep.status is distinct from p_keep_status)
     or (p_other_status is not null and v_other.status is distinct from p_other_status)
     or (p_keep_answer is not null and v_keep.answer is distinct from p_keep_answer)
     or (p_other_answer is not null and v_other.answer is distinct from p_other_answer)
     or v_keep.replaced_by is not null
     or v_other.replaced_by is not null then
    raise exception using errcode = '22023', message = 'an answer changed since the page loaded, read it again';
  end if;

  if v_keep.status = 'undone'
     or v_other.status = 'undone'
     or v_keep.replaced_by is not null
     or v_other.replaced_by is not null then
    raise exception using errcode = '22023', message = 'an answer is no longer active, read it again';
  end if;

  if v_keep.status = 'unconfirmed' then
    update public.knowledge_entries
    set status = 'approved', approved_by = v_staff_id
    where id = p_keep_id;

    update public.knowledge_log
    set details = details || jsonb_build_object('settled_with', p_other_id, 'mode', p_mode)
    where id = (
      select id
      from public.knowledge_log
      where entry_id = p_keep_id and action = 'confirm'
      order by id desc
      limit 1
    );
  else
    insert into public.knowledge_log (entry_id, action, actor, details)
    values (
      p_keep_id,
      'confirm',
      v_staff_id::text,
      jsonb_build_object('settled_with', p_other_id, 'mode', p_mode)
    );
  end if;

  update public.knowledge_entries
  set status = 'undone'
  where id = p_other_id and status <> 'undone';

  if found then
    update public.knowledge_log
    set details = details || jsonb_build_object('settled_with', p_keep_id, 'mode', p_mode)
    where id = (
      select id
      from public.knowledge_log
      where entry_id = p_other_id and action = 'undo'
      order by id desc
      limit 1
    );
  end if;

  with moved as (
    update public.knowledge_entries
    set replaced_by = p_keep_id
    where replaced_by = p_other_id
    returning id
  )
  select coalesce(array_agg(id), '{}')
  into v_moved_ids
  from moved;

  if coalesce(array_length(v_moved_ids, 1), 0) > 0 then
    update public.knowledge_log
    set details = details || jsonb_build_object('settled_with', p_keep_id, 'mode', p_mode)
    where id in (
      select distinct on (entry_id) id
      from public.knowledge_log
      where entry_id = any(v_moved_ids) and action = 'replace'
      order by entry_id, id desc
    );
  end if;

  return 'settled';
end;
$$;

revoke all on function public.settle_answers(bigint, bigint, text, text, text, text, text) from public, anon, service_role;
grant execute on function public.settle_answers(bigint, bigint, text, text, text, text, text) to authenticated;
