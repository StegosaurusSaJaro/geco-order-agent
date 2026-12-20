do $$
declare
  v_function constant regprocedure := 'public.decide_signup(bigint, text, text, text, smallint)';
  v_expected_config constant text[] := array['search_path=pg_catalog, public, pg_temp'];
  v_config text[];
  v_security_definer boolean;
begin
  select proconfig, prosecdef into v_config, v_security_definer
  from pg_proc
  where oid = v_function;

  if v_config is distinct from v_expected_config then
    raise exception 'unexpected decide_signup settings: %', v_config;
  end if;

  if v_security_definer is distinct from true then
    raise exception 'decide_signup is no longer security definer';
  end if;

  if has_function_privilege('anon', v_function, 'EXECUTE') then
    raise exception 'anon unexpectedly has EXECUTE privilege on decide_signup';
  end if;
end
$$;
