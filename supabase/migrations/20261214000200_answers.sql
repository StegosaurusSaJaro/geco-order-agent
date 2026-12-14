create schema if not exists extensions;
create extension if not exists pg_trgm with schema extensions;
grant usage on schema extensions to service_role;

create table public.product_facts (
  sku text not null references public.products(sku),
  fact text not null check (fact in ('gluten_free', 'contains_nuts', 'halal')),
  value text not null default 'unknown' check (value in ('yes', 'no', 'unknown')),
  confirmed_by uuid,
  confirmed_at timestamptz,
  primary key (sku, fact)
);

create table public.knowledge_entries (
  id bigint generated always as identity primary key,
  title text not null,
  topic text not null,
  answer text not null,
  wordings text not null default '',
  audience text not null check (audience in ('buyers', 'staff')),
  source text not null,
  status text not null check (status in ('unconfirmed', 'approved', 'undone')),
  approved_by uuid,
  check_again_on date not null,
  replaced_by bigint references public.knowledge_entries(id),
  created_at timestamptz not null default now(),
  search_text tsvector generated always as (
    setweight(to_tsvector('english', title || ' ' || wordings), 'A')
    || setweight(to_tsvector('english', topic), 'B')
    || setweight(to_tsvector('english', answer), 'D')
  ) stored
);

create table public.open_questions (
  id bigint generated always as identity primary key,
  conversation_id uuid not null references public.conversations(id),
  question text not null,
  kind text not null check (kind in ('product_fact', 'policy')),
  sku text references public.products(sku),
  fact text check (fact in ('gluten_free', 'contains_nuts', 'halal')),
  food_safety boolean not null,
  answer text,
  answered_by uuid,
  answered_at timestamptz,
  answer_sent_at timestamptz,
  created_at timestamptz not null default now(),
  check (kind = 'product_fact' or (sku is null and fact is null))
);

alter table public.product_facts enable row level security;
alter table public.knowledge_entries enable row level security;
alter table public.open_questions enable row level security;
create policy authenticated_select_product_facts on public.product_facts for select to authenticated using (true);
create policy authenticated_select_knowledge_entries on public.knowledge_entries for select to authenticated using (true);
create policy authenticated_select_open_questions on public.open_questions for select to authenticated using (true);

revoke all on public.product_facts, public.knowledge_entries, public.open_questions from public, anon, authenticated;
revoke all on sequence public.knowledge_entries_id_seq, public.open_questions_id_seq from public, anon, authenticated;
grant select on public.product_facts, public.knowledge_entries, public.open_questions to authenticated;
grant all on public.product_facts, public.knowledge_entries, public.open_questions to service_role;
grant usage, select on sequence public.knowledge_entries_id_seq, public.open_questions_id_seq to service_role;

create or replace function public.search_knowledge(
  p_question text,
  p_closeness real default 0.5,
  p_typo_weight real default 0.5,
  p_minimum real default 0.0,
  p_top int default 3
)
returns table (id bigint, title text, topic text, answer text, score real)
language sql
stable
security invoker
set search_path = pg_catalog, public, extensions, pg_temp
as $$
  with words as (
    select word, plainto_tsquery('english', word) as query
    from (select distinct regexp_split_to_table(lower(p_question), '[^a-z0-9]+') as word) split
    where word <> all (string_to_array(
        'po ba ang ng na sa yung nyo niyo kayo kami ko mo may meron pwede lang nga mga at o ay si pa hindi naman din rin namin amin natin ito yan yun kasi mag',
        ' '))
      and numnode(plainto_tsquery('english', word)) > 0
  ), scored as (
    select e.id, e.title, e.topic, e.answer, sum(case
      when e.search_text @@ w.query then ts_rank('{0.1,0.2,0.5,1.0}'::float4[], e.search_text, w.query)
      when word_similarity(w.word, e.title || ' ' || e.wordings) >= p_closeness
        then p_typo_weight * word_similarity(w.word, e.title || ' ' || e.wordings)
      else 0 end)::real as score
    from public.knowledge_entries e cross join words w
    where e.status = 'approved'
      and e.audience = 'buyers'
      and e.replaced_by is null
      and e.check_again_on >= (now() at time zone 'Asia/Manila')::date
    group by e.id
  )
  select s.id, s.title, s.topic, s.answer, s.score
  from scored s
  where s.score > p_minimum
  order by s.score desc, s.id
  limit p_top;
$$;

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

create or replace function public.confirm_answer(
  p_entry_id bigint default null,
  p_sku text default null,
  p_fact text default null,
  p_value text default null
)
returns text
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  v_staff_id uuid := auth.uid();
  v_saved_value text;
begin
  if v_staff_id is null then
    raise exception using errcode = '42501', message = 'sign-in required to confirm an answer';
  end if;

  if p_entry_id is not null then
    update public.knowledge_entries
    set status = 'approved', approved_by = v_staff_id
    where id = p_entry_id and status = 'unconfirmed' and replaced_by is null;
  elsif p_value is null then
    return 'handled';
  else
    select value into v_saved_value
    from public.product_facts
    where sku = p_sku and fact = p_fact
    for update;

    if v_saved_value is distinct from p_value and v_saved_value is not null then
      raise exception using errcode = '22023', message = 'the saved value changed, read it again';
    end if;

    update public.product_facts
    set confirmed_by = v_staff_id, confirmed_at = now()
    where sku = p_sku and fact = p_fact and value <> 'unknown' and confirmed_at is null;
  end if;

  if not found then
    return 'handled';
  end if;

  return 'confirmed';
end;
$$;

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

revoke all on function public.search_knowledge(text, real, real, real, int) from public, anon, authenticated;
grant execute on function public.search_knowledge(text, real, real, real, int) to service_role;

revoke all on function public.answer_question(bigint, text) from public, anon, service_role;
revoke all on function public.confirm_answer(bigint, text, text, text) from public, anon, service_role;
revoke all on function public.undo_save(bigint, text, text) from public, anon, service_role;
grant execute on function public.answer_question(bigint, text) to authenticated;
grant execute on function public.confirm_answer(bigint, text, text, text) to authenticated;
grant execute on function public.undo_save(bigint, text, text) to authenticated;

alter publication supabase_realtime add table public.product_facts, public.knowledge_entries, public.open_questions;
