do $$
declare
  v_count bigint;
begin
  select count(*) into v_count
  from (values
    ('public.search_knowledge(text, real, real, real, integer)', 'service_role'),
    ('public.answer_question(bigint, text)', 'authenticated'),
    ('public.confirm_answer(bigint, text, text, text)', 'authenticated'),
    ('public.undo_save(bigint, text, text)', 'authenticated')
  ) as allowed(signature, role_name)
  cross join (values ('anon'), ('authenticated'), ('service_role')) as roles(role_name)
  where has_function_privilege(roles.role_name, allowed.signature, 'EXECUTE')
    <> (roles.role_name = allowed.role_name);
  if v_count > 0 then
    raise exception 'answer function execute rights mismatch (count=%)', v_count;
  end if;

  select count(*) into v_count
  from (values
    ('public.search_knowledge(text, real, real, real, integer)', false, 'pg_catalog, public, extensions, pg_temp'),
    ('public.answer_question(bigint, text)', true, 'pg_catalog, public, pg_temp'),
    ('public.confirm_answer(bigint, text, text, text)', true, 'pg_catalog, public, pg_temp'),
    ('public.undo_save(bigint, text, text)', true, 'pg_catalog, public, pg_temp')
  ) as expected(signature, is_definer, search_path)
  join pg_proc p on p.oid = expected.signature::regprocedure
  where p.prosecdef <> expected.is_definer
    or p.proconfig is distinct from array['search_path=' || expected.search_path];
  if v_count > 0 then
    raise exception 'answer function security settings mismatch (count=%)', v_count;
  end if;

  select count(*) into v_count
  from pg_publication_tables
  where pubname = 'supabase_realtime'
    and tablename in ('product_facts', 'knowledge_entries', 'open_questions');
  if v_count <> 3 then
    raise exception 'Expected 3 answer tables in live updates, got %', v_count;
  end if;
end
$$;
