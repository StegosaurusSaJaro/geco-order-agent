do $$
declare
  v_staff_id constant uuid := '40000000-0000-4000-8000-000000000001';
  v_customer_1 constant uuid := '10000000-0000-4000-8000-000000000001';
  v_customer_2 constant uuid := '10000000-0000-4000-8000-000000000002';
  v_conv_1 constant uuid := '20000000-0000-4000-8000-000000000001';
  v_sku_1 constant text := 'DRY-OAT-1L';
  v_sku_2 constant text := 'COF-ARB-1K';
  v_count bigint;
  v_msg_id uuid;
  v_order_id uuid;
  v_log_1 bigint;
  v_log_2 bigint;
  v_log_not_sold bigint;
  v_log_general bigint;
  v_result text;
begin
  select count(*) into v_count
  from information_schema.columns
  where table_schema = 'public'
    and table_name = 'order_lines'
    and column_name = 'source_word'
    and data_type = 'text'
    and is_nullable = 'YES';
  if v_count <> 1 then
    raise exception 'order_lines.source_word missing or wrong type (count=%)', v_count;
  end if;

  if not exists (
    select 1
    from pg_publication_tables
    where pubname = 'supabase_realtime'
      and schemaname = 'public'
      and tablename = 'word_log'
  ) then
    raise exception 'word_log missing from supabase_realtime publication';
  end if;

  if has_function_privilege('anon', 'public.teach_word(bigint, text)', 'EXECUTE')
     or has_function_privilege('authenticated', 'public.teach_word(bigint, text)', 'EXECUTE') then
    raise exception 'unexpected EXECUTE privilege on teach_word';
  end if;

  if has_function_privilege('anon', 'public.review_word(bigint, text, text)', 'EXECUTE')
     or has_function_privilege('service_role', 'public.review_word(bigint, text, text)', 'EXECUTE') then
    raise exception 'unexpected EXECUTE privilege on review_word';
  end if;

  begin
    begin
      insert into word_log (customer_id, word, question_kind, offered_skus)
      values (v_customer_1, 'oat', 'did_you_mean', array[v_sku_1, v_sku_2, 'DRY-EGG-30', 'COF-ROB-1K']);
      raise exception 'Expected check_violation when offered_skus has more than 3 items';
    exception
      when check_violation then
        null;
    end;

    begin
      insert into word_log (customer_id, word, quantity, question_kind)
      values (v_customer_1, 'oat', 'NaN'::numeric, 'did_you_mean');
      raise exception 'Expected check_violation when quantity is NaN';
    exception
      when check_violation then
        null;
    end;

    begin
      insert into word_log (customer_id, word, question_kind)
      values (v_customer_1, E'\t\n', 'did_you_mean');
      raise exception 'Expected check_violation when word_log.word is whitespace only';
    exception
      when check_violation then
        null;
    end;

    begin
      insert into learned_aliases (word, sku, customer_id, source)
      values (E'\t\n', v_sku_1, v_customer_1, 'buyer');
      raise exception 'Expected check_violation when learned_aliases.word is whitespace only';
    exception
      when check_violation then
        null;
    end;

    insert into messages (conversation_id, direction, author, kind, body)
    values (v_conv_1, 'in', 'customer', 'text', '2 oatmilk pls')
    returning id into v_msg_id;

    insert into orders (customer_id, conversation_id, status, source, total)
    values (v_customer_1, v_conv_1, 'draft', 'text', 0.00)
    returning id into v_order_id;

    insert into word_log (message_id, customer_id, order_id, word, quantity, question_kind, offered_skus)
    values (v_msg_id, v_customer_1, v_order_id, '  OatMilk  ', 2, 'did_you_mean', array[v_sku_1])
    returning id into v_log_1;

    delete from messages where id = v_msg_id;
    delete from orders where id = v_order_id;

    if not exists (
      select 1 from word_log where id = v_log_1 and message_id is null and order_id is null
    ) then
      raise exception 'Expected word_log row to remain with null message_id and order_id after delete';
    end if;

    insert into word_log (customer_id, word, question_kind, offered_skus)
    values (v_customer_2, 'oatmilk', 'did_you_mean', array[v_sku_1])
    returning id into v_log_2;

    insert into word_log (customer_id, word, question_kind)
    values (v_customer_1, 'matcha', 'not_sold')
    returning id into v_log_not_sold;

    insert into word_log (customer_id, word, question_kind)
    values (v_customer_1, 'milk', 'general_word')
    returning id into v_log_general;

    set local role service_role;

    begin
      perform teach_word(v_log_not_sold, v_sku_1);
      raise exception 'Expected invalid_parameter_value when teaching not_sold word';
    exception
      when invalid_parameter_value then
        null;
    end;

    begin
      perform teach_word(v_log_general, v_sku_1);
      raise exception 'Expected invalid_parameter_value when teaching general_word';
    exception
      when invalid_parameter_value then
        null;
    end;

    v_result := teach_word(v_log_1, v_sku_1);
    if v_result is distinct from 'taught' then
      raise exception 'Expected first teach_word to return taught, got %', v_result;
    end if;

    v_result := teach_word(v_log_2, v_sku_1);
    if v_result is distinct from 'shared' then
      raise exception 'Expected second teach_word to return shared, got %', v_result;
    end if;

    reset role;
    set local role authenticated;
    perform set_config('request.jwt.claim.sub', '', true);

    begin
      perform review_word(v_log_not_sold, 'dismiss');
      raise exception 'Expected insufficient_privilege when auth.uid() is null';
    exception
      when insufficient_privilege then
        null;
    end;

    perform set_config('request.jwt.claim.sub', v_staff_id::text, true);

    begin
      perform review_word(v_log_not_sold, 'approve', v_sku_1);
      raise exception 'Expected invalid_parameter_value when approving not_sold word';
    exception
      when invalid_parameter_value then
        null;
    end;

    begin
      perform review_word(v_log_general, 'approve', v_sku_1);
      raise exception 'Expected invalid_parameter_value when approving general_word';
    exception
      when invalid_parameter_value then
        null;
    end;

    v_result := review_word(v_log_not_sold, 'dismiss');
    if v_result is distinct from 'dismissed' then
      raise exception 'Expected review_word dismiss on not_sold to return dismissed, got %', v_result;
    end if;

    v_result := review_word(v_log_general, 'dismiss');
    if v_result is distinct from 'dismissed' then
      raise exception 'Expected review_word dismiss on general_word to return dismissed, got %', v_result;
    end if;

    raise exception using errcode = 'P9999', message = 'rollback learning check writes';
  exception
    when sqlstate 'P9999' then
      null;
  end;

  reset role;
end
$$;
