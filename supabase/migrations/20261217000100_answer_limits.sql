create or replace function public.add_staff_entry(p_question text, p_answer text)
returns text
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  v_staff_id uuid := auth.uid();
  v_question text := regexp_replace(p_question, '^\s+|\s+$', '', 'g');
  v_answer text := regexp_replace(p_answer, '^\s+|\s+$', '', 'g');
begin
  if v_staff_id is null then
    raise exception using errcode = '42501', message = 'sign-in required to add an entry';
  end if;

  if coalesce(v_question, '') = '' or coalesce(v_answer, '') = '' then
    raise exception using errcode = '22023', message = 'a question and an answer are both needed';
  end if;

  if char_length(v_question) > 500 then
    raise exception using errcode = '22023', message = 'The question can be at most 500 characters.';
  end if;

  if char_length(v_answer) > 4000 then
    raise exception using errcode = '22023', message = 'The answer can be at most 4000 characters.';
  end if;

  insert into public.open_questions (conversation_id, question, kind, food_safety, answer, answered_by, answered_at, answer_sent_at)
  values (null, v_question, 'policy', false, v_answer, v_staff_id, now(), now());

  return 'added';
end;
$$;

revoke all on function public.add_staff_entry(text, text) from public, anon, service_role;
grant execute on function public.add_staff_entry(text, text) to authenticated;

create or replace function public.answer_question(p_id bigint, p_answer text)
returns text
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  v_staff_id uuid := auth.uid();
  v_question public.open_questions%rowtype;
  v_answer text := regexp_replace(p_answer, '^\s+|\s+$', '', 'g');
begin
  if v_staff_id is null then
    raise exception using errcode = '42501', message = 'sign-in required to answer a question';
  end if;

  if coalesce(v_answer, '') = '' then
    raise exception using errcode = '22023', message = 'invalid answer';
  end if;

  if char_length(v_answer) > 4000 then
    raise exception using errcode = '22023', message = 'The answer can be at most 4000 characters.';
  end if;

  select * into v_question
  from public.open_questions
  where id = p_id and answered_at is null
  for update;

  if not found then
    return 'handled';
  end if;

  if v_question.sku is not null and v_question.fact is not null then
    v_answer := lower(v_answer);
    if v_answer not in ('yes', 'no') then
      raise exception using errcode = '22023', message = 'a product fact answer is yes or no';
    end if;

    insert into public.product_facts (sku, fact, value)
    values (v_question.sku, v_question.fact, v_answer)
    on conflict (sku, fact)
    do update set value = excluded.value, confirmed_by = null, confirmed_at = null;
  end if;

  update public.open_questions
  set answer = v_answer,
      answered_by = v_staff_id,
      answered_at = now()
  where id = v_question.id;

  return 'answered';
end;
$$;

revoke all on function public.answer_question(bigint, text) from public, anon, service_role;
grant execute on function public.answer_question(bigint, text) to authenticated;
