do $$
declare
  v_count bigint;
begin
  select count(*) into v_count
  from (values ('public.apply_change_card(bigint)', 'authenticated'), ('public.cancel_change_card(bigint)', 'authenticated')) as allowed(signature, role_name)
  cross join (values ('anon'), ('authenticated'), ('service_role')) as roles(role_name)
  where has_function_privilege(roles.role_name, allowed.signature, 'EXECUTE')
    <> (roles.role_name = allowed.role_name);
  if v_count > 0 then
    raise exception 'change card function execute rights mismatch (count=%)', v_count;
  end if;

  select count(*) into v_count
  from pg_proc p
  where p.oid in ('public.apply_change_card(bigint)'::regprocedure, 'public.cancel_change_card(bigint)'::regprocedure)
    and (not p.prosecdef or p.proconfig is distinct from array['search_path=pg_catalog, public, pg_temp']);
  if v_count > 0 then
    raise exception 'apply_change_card and cancel_change_card must be security definer with a pinned search_path';
  end if;

  if has_table_privilege('anon', 'public.change_cards', 'SELECT')
    or has_table_privilege('authenticated', 'public.change_cards', 'INSERT, UPDATE, DELETE, TRUNCATE')
    or not has_table_privilege('authenticated', 'public.change_cards', 'SELECT') then
    raise exception 'Unexpected change_cards table privileges';
  end if;

  select count(*) into v_count
  from pg_publication_tables
  where pubname = 'supabase_realtime' and schemaname = 'public' and tablename = 'change_cards';
  if v_count <> 1 then
    raise exception 'Expected change_cards in supabase_realtime';
  end if;
end
$$;
