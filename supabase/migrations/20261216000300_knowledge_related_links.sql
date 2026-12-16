alter table public.knowledge_links
  drop constraint knowledge_links_kind_check,
  add constraint knowledge_links_kind_check check (kind in ('conflicts_with', 'derived_from', 'related_to'));

create or replace function public.undo_save(
  p_entry_id bigint default null,
  p_sku text default null,
  p_fact text default null
)
returns text
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
begin
  if auth.uid() is null then
    raise exception using errcode = '42501', message = 'sign-in required to undo a saved answer';
  end if;

  if p_entry_id is not null then
    update public.knowledge_entries
    set status = 'undone'
    where id = p_entry_id and status <> 'undone' and replaced_by is null;

    if not found then
      return 'handled';
    end if;

    update public.knowledge_entries
    set replaced_by = null
    where replaced_by = p_entry_id;

    delete from public.knowledge_links
    where from_id = p_entry_id or to_id = p_entry_id;

    return 'undone';
  end if;

  update public.product_facts
  set value = 'unknown', confirmed_by = null, confirmed_at = null
  where sku = p_sku and fact = p_fact and value <> 'unknown';

  if not found then
    return 'handled';
  end if;

  return 'undone';
end;
$$;
