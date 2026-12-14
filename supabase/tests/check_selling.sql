do $$
declare
  v_staff_id constant uuid := '40000000-0000-4000-8000-000000000001';
  v_sku constant text := 'DRY-OAT-1L';
  v_count bigint;
  v_offer_id bigint;
  v_event_id bigint;
  v_follow_up_id bigint;
  v_tier_id smallint;
  v_t1_price numeric(10,2);
  v_t2_price numeric(10,2);
  v_t3_price numeric(10,2);
begin
  select count(*) into v_count
  from information_schema.columns
  where table_schema = 'public'
    and table_name = 'products'
    and column_name in ('cost', 'min_stock', 'pack_size', 'supplier', 'supplier_days');
  if v_count <> 5 then
    raise exception 'Expected 5 new columns on products, got %', v_count;
  end if;

  select count(*) into v_count
  from information_schema.columns
  where table_schema = 'public'
    and table_name = 'customers'
    and column_name = 'follow_ups_stopped_at'
    and data_type = 'timestamp with time zone';
  if v_count <> 1 then
    raise exception 'customers.follow_ups_stopped_at column missing or wrong type';
  end if;

  select count(*) into v_count
  from information_schema.columns
  where table_schema = 'public'
    and table_name = 'order_lines'
    and column_name = 'offer_id'
    and data_type = 'bigint';
  if v_count <> 1 then
    raise exception 'order_lines.offer_id column missing or wrong type';
  end if;

  if has_function_privilege('anon', 'public.save_offer(text, numeric, timestamptz, timestamptz, int)', 'EXECUTE') then
    raise exception 'anon unexpectedly has EXECUTE privilege on save_offer';
  end if;

  if has_function_privilege('service_role', 'public.save_offer(text, numeric, timestamptz, timestamptz, int)', 'EXECUTE') then
    raise exception 'service_role unexpectedly has EXECUTE privilege on save_offer';
  end if;

  if not has_function_privilege('authenticated', 'public.save_offer(text, numeric, timestamptz, timestamptz, int)', 'EXECUTE') then
    raise exception 'authenticated missing EXECUTE privilege on save_offer';
  end if;

  begin
    begin
      update products set cost = -1 where sku = v_sku;
      raise exception 'Expected check_violation for negative cost';
    exception
      when check_violation then
        null;
    end;

    begin
      update products set cost = 'NaN'::numeric where sku = v_sku;
      raise exception 'Expected check_violation for NaN cost';
    exception
      when check_violation then
        null;
    end;

    begin
      update products set min_stock = -1 where sku = v_sku;
      raise exception 'Expected check_violation for negative min_stock';
    exception
      when check_violation then
        null;
    end;

    begin
      update products set pack_size = 0 where sku = v_sku;
      raise exception 'Expected check_violation for zero pack_size';
    exception
      when check_violation then
        null;
    end;

    begin
      update products set supplier_days = -1 where sku = v_sku;
      raise exception 'Expected check_violation for negative supplier_days';
    exception
      when check_violation then
        null;
    end;

    insert into events (name, starts_on, ends_on, sales_rise_from, sales_rise_to, multiplier, affected_skus)
    values ('Christmas', '2026-12-25', '2026-12-26', '2026-12-18', '2026-12-26', 1.35, array[v_sku])
    returning id into v_event_id;

    insert into follow_ups (customer_id, kind, claimed_at, sent_at)
    values ('10000000-0000-4000-8000-000000000001', 'reminder', now(), now())
    returning id into v_follow_up_id;

    set local role authenticated;
    perform set_config('request.jwt.claim.sub', '', true);

    begin
      perform save_offer(v_sku, 10.00, '2026-12-15T00:00:00Z', '2026-12-22T00:00:00Z', 0);
      raise exception 'Expected save_offer to refuse null auth.uid()';
    exception
      when insufficient_privilege then
        null;
    end;

    perform set_config('request.jwt.claim.sub', v_staff_id::text, true);

    begin
      perform save_offer(v_sku, 10.00, '2026-12-15T00:00:00Z', '2026-12-22T00:00:00Z', 0);
      raise exception 'Expected save_offer to refuse product without cost';
    exception
      when invalid_parameter_value then
        null;
    end;

    reset role;

    update products
    set cost = 10.00, min_stock = 5.00, pack_size = 12, supplier = 'Oat Co', supplier_days = 3
    where sku = v_sku;

    for v_tier_id in 1..3 loop
      v_t1_price := case when v_tier_id = 1 then 15.00 else 20.00 end;
      v_t2_price := case when v_tier_id = 2 then 15.00 else 20.00 end;
      v_t3_price := case when v_tier_id = 3 then 15.00 else 20.00 end;

      update tier_prices set unit_price = v_t1_price where tier_id = 1 and sku = v_sku;
      update tier_prices set unit_price = v_t2_price where tier_id = 2 and sku = v_sku;
      update tier_prices set unit_price = v_t3_price where tier_id = 3 and sku = v_sku;

      set local role authenticated;
      perform set_config('request.jwt.claim.sub', v_staff_id::text, true);

      begin
        perform save_offer(v_sku, 30.07, '2026-12-15T00:00:00Z', '2026-12-22T00:00:00Z', 0);
        raise exception 'Expected save_offer to refuse tier % one cent below floor', v_tier_id;
      exception
        when invalid_parameter_value then
          null;
      end;

      v_offer_id := save_offer(v_sku, 30.00, '2026-12-15T00:00:00Z', '2026-12-22T00:00:00Z', 2);
      if v_offer_id is null then
        raise exception 'Expected save_offer to return offer id for tier % at floor', v_tier_id;
      end if;

      reset role;
    end loop;

    update products set cost = 66.67 where sku = v_sku;
    update tier_prices set unit_price = 100.00 where sku = v_sku;

    set local role authenticated;
    perform set_config('request.jwt.claim.sub', v_staff_id::text, true);

    begin
      perform save_offer(v_sku, 30.005, '2026-12-15T00:00:00Z', '2026-12-22T00:00:00Z', 0);
      raise exception 'Expected save_offer to refuse 30.005 when rounded percent 30.01 breaches floor';
    exception
      when invalid_parameter_value then
        null;
    end;

    begin
      perform save_offer(v_sku, 0.004, '2026-12-15T00:00:00Z', '2026-12-22T00:00:00Z', 0);
      raise exception 'Expected save_offer to refuse 0.004 rounding to 0.00';
    exception
      when invalid_parameter_value then
        null;
    end;

    begin
      perform save_offer(v_sku, 99.996, '2026-12-15T00:00:00Z', '2026-12-22T00:00:00Z', 0);
      raise exception 'Expected save_offer to refuse 99.996 rounding to 100.00';
    exception
      when invalid_parameter_value then
        null;
    end;

    reset role;

    update products set cost = 10.00 where sku = v_sku;
    update tier_prices set unit_price = 15.00 where sku = v_sku;

    set local role authenticated;
    perform set_config('request.jwt.claim.sub', v_staff_id::text, true);
    v_offer_id := save_offer(v_sku, 30.03, '2026-12-15T00:00:00Z', '2026-12-22T00:00:00Z', 0);
    if v_offer_id is null then
      raise exception 'Expected save_offer to round offer price 10.4955 to nearest cent 10.50';
    end if;
    reset role;

    update products set cost = 10.01 where sku = v_sku;
    update tier_prices set unit_price = 15.01 where sku = v_sku;

    set local role authenticated;
    perform set_config('request.jwt.claim.sub', v_staff_id::text, true);
    begin
      perform save_offer(v_sku, 30.00, '2026-12-15T00:00:00Z', '2026-12-22T00:00:00Z', 0);
      raise exception 'Expected save_offer to round floor up to cent and refuse 10.51 < 10.5105';
    exception
      when invalid_parameter_value then
        null;
    end;
    reset role;

    update tier_prices set unit_price = 15.03 where sku = v_sku;

    set local role authenticated;
    perform set_config('request.jwt.claim.sub', v_staff_id::text, true);
    v_offer_id := save_offer(v_sku, 30.00, '2026-12-15T00:00:00Z', '2026-12-22T00:00:00Z', 0);
    if v_offer_id is null then
      raise exception 'Expected save_offer to accept offer price 10.52 at rounded-up floor';
    end if;
    reset role;

    delete from tier_prices where tier_id = 2 and sku = v_sku;

    set local role authenticated;
    perform set_config('request.jwt.claim.sub', v_staff_id::text, true);
    begin
      perform save_offer(v_sku, 10.00, '2026-12-15T00:00:00Z', '2026-12-22T00:00:00Z', 0);
      raise exception 'Expected save_offer to refuse when a tier price is missing';
    exception
      when invalid_parameter_value then
        null;
    end;
    reset role;

    insert into tier_prices (tier_id, sku, unit_price) values (2, v_sku, 15.03);

    set local role authenticated;
    perform set_config('request.jwt.claim.sub', v_staff_id::text, true);
    execute $q$
      create function pg_temp.escalate(u pg_catalog.uuid) returns boolean language plpgsql as $f$
      begin
        raise exception 'pg_temp.escalate ran inside save_offer';
      end;
      $f$;
      create domain pg_temp.uuid as pg_catalog.uuid check (pg_temp.escalate(value));
    $q$;
    v_offer_id := save_offer(v_sku, 10.00, '2026-12-15T00:00:00Z', '2026-12-22T00:00:00Z', 0);
    if v_offer_id is null then
      raise exception 'Expected save_offer to succeed while ignoring pg_temp shadowing';
    end if;
    execute 'drop domain pg_temp.uuid; drop function pg_temp.escalate(pg_catalog.uuid);';
    reset role;

    set local role anon;
    begin
      perform save_offer(v_sku, 10.00, '2026-12-15T00:00:00Z', '2026-12-22T00:00:00Z', 0);
      raise exception 'Expected insufficient_privilege when anon calls save_offer';
    exception
      when insufficient_privilege then
        null;
    end;

    set local role service_role;
    begin
      perform save_offer(v_sku, 10.00, '2026-12-15T00:00:00Z', '2026-12-22T00:00:00Z', 0);
      raise exception 'Expected insufficient_privilege when service_role calls save_offer';
    exception
      when insufficient_privilege then
        null;
    end;

    raise exception using errcode = 'P9999', message = 'rollback selling test writes';
  exception
    when sqlstate 'P9999' then
      null;
  end;

  reset role;
end
$$;
