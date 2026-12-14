do $$
declare
  v_staff_id constant uuid := '40000000-0000-4000-8000-000000000001';
  v_sku_a constant text := 'DRY-OAT-1L';
  v_sku_b constant text := 'COF-ARB-1K';
  v_count bigint;
  v_role record;
  v_goal_id bigint;
  v_job_id bigint;
  v_order_id bigint;
  v_stock_before_a numeric(10,2);
  v_stock_before_b numeric(10,2);
  v_stock_after_a numeric(10,2);
  v_stock_after_b numeric(10,2);
  v_status text;
begin
  select count(*) into v_count
  from pg_publication_tables
  where pubname = 'supabase_realtime'
    and schemaname = 'public'
    and tablename = 'supplier_orders';
  if v_count <> 1 then
    raise exception 'Expected supplier_orders in supabase_realtime, got %', v_count;
  end if;

  for v_role in
    select *
    from (values
      ('anon', false, false),
      ('authenticated', true, false),
      ('service_role', false, true)
    ) as roles(name, staff_allowed, bot_allowed)
  loop
    if has_function_privilege(v_role.name, 'public.draft_supplier_order(bigint, jsonb, text)', 'EXECUTE') <> v_role.bot_allowed
      or has_function_privilege(v_role.name, 'public.review_supplier_order(bigint, text, jsonb)', 'EXECUTE') <> v_role.staff_allowed
      or has_function_privilege(v_role.name, 'public.receive_supplier_order(bigint, jsonb)', 'EXECUTE') <> v_role.staff_allowed then
      raise exception 'Unexpected supplier order function privileges for %', v_role.name;
    end if;
  end loop;

  begin
    select stock_qty into v_stock_before_a from public.products where sku = v_sku_a;
    select stock_qty into v_stock_before_b from public.products where sku = v_sku_b;

    insert into public.goals (kind, staff_text, picked_items)
    values ('goal', 'Restock check', array['restock'])
    returning id into v_goal_id;

    insert into public.jobs (goal_id, agent, task, reason, status)
    values (v_goal_id, 'restock', 'draft_supplier_order', 'Low stock', 'running')
    returning id into v_job_id;

    set local role service_role;

    v_order_id := public.draft_supplier_order(
      v_job_id,
      jsonb_build_array(
        jsonb_build_object('sku', v_sku_a, 'packs', 2),
        jsonb_build_object('sku', v_sku_b, 'packs', 1)
      ),
      'Test Supplier'
    );

    select status into v_status from public.supplier_orders where id = v_order_id;
    if v_status <> 'waiting' then
      raise exception 'Expected new supplier order status waiting, got %', v_status;
    end if;

    begin
      perform public.draft_supplier_order(
        v_job_id,
        jsonb_build_array(jsonb_build_object('sku', v_sku_a, 'packs', 1)),
        'Test Supplier'
      );
      raise exception 'Expected duplicate waiting draft to be refused';
    exception
      when object_not_in_prerequisite_state then
        null;
    end;

    set local role authenticated;
    perform set_config('request.jwt.claim.sub', '', true);

    begin
      perform public.review_supplier_order(v_order_id, 'reject', null);
      raise exception 'Expected review_supplier_order to refuse null auth.uid()';
    exception
      when insufficient_privilege then
        null;
    end;

    perform set_config('request.jwt.claim.sub', v_staff_id::text, true);

    begin
      perform public.review_supplier_order(
        v_order_id,
        'approve',
        jsonb_build_array(
          jsonb_build_object('sku', v_sku_a, 'packs', 0),
          jsonb_build_object('sku', v_sku_b, 'packs', 0)
        )
      );
      raise exception 'Expected all-zero approval to be refused';
    exception
      when invalid_parameter_value then
        null;
    end;

    v_status := public.review_supplier_order(
      v_order_id,
      'approve',
      jsonb_build_array(
        jsonb_build_object('sku', v_sku_a, 'packs', 3),
        jsonb_build_object('sku', v_sku_b, 'packs', 0)
      )
    );
    if v_status <> 'sent' then
      raise exception 'Expected review_supplier_order to return sent, got %', v_status;
    end if;

    begin
      perform public.review_supplier_order(v_order_id, 'reject', null);
      raise exception 'Expected second review_supplier_order to be refused';
    exception
      when object_not_in_prerequisite_state then
        null;
    end;

    v_status := public.receive_supplier_order(
      v_order_id,
      jsonb_build_array(
        jsonb_build_object('sku', v_sku_a, 'qty', 10),
        jsonb_build_object('sku', v_sku_b, 'qty', 0)
      )
    );
    if v_status <> 'received' then
      raise exception 'Expected receive_supplier_order to return received, got %', v_status;
    end if;

    begin
      perform public.receive_supplier_order(
        v_order_id,
        jsonb_build_array(
          jsonb_build_object('sku', v_sku_a, 'qty', 10),
          jsonb_build_object('sku', v_sku_b, 'qty', 0)
        )
      );
      raise exception 'Expected second receive_supplier_order to be refused';
    exception
      when object_not_in_prerequisite_state then
        null;
    end;

    reset role;

    select stock_qty into v_stock_after_a from public.products where sku = v_sku_a;
    select stock_qty into v_stock_after_b from public.products where sku = v_sku_b;
    if v_stock_after_a <> v_stock_before_a + 10 or v_stock_after_b <> v_stock_before_b then
      raise exception 'Unexpected stock_qty after receive: %, %', v_stock_after_a, v_stock_after_b;
    end if;

    raise exception using errcode = 'P9999', message = 'rollback supplier order test writes';
  exception
    when sqlstate 'P9999' then
      null;
  end;

  reset role;
end
$$;
