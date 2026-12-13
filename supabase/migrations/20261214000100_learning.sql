create table public.learned_aliases (
  id bigint generated always as identity primary key,
  word text not null check (char_length(btrim(word)) between 1 and 120 and word ~ '\S'),
  sku text not null references public.products(sku),
  customer_id uuid references public.customers(id) on delete cascade,
  source text not null check (source in ('buyer', 'auto', 'staff')),
  approved_by uuid,
  created_at timestamptz not null default now()
);

create unique index learned_aliases_shared_uniq
  on public.learned_aliases (lower(btrim(word)))
  where customer_id is null;

create unique index learned_aliases_customer_uniq
  on public.learned_aliases (lower(btrim(word)), customer_id)
  where customer_id is not null;

create index idx_learned_aliases_sku on public.learned_aliases(sku);
create index idx_learned_aliases_customer_id on public.learned_aliases(customer_id);

create table public.word_log (
  id bigint generated always as identity primary key,
  message_id uuid references public.messages(id) on delete set null,
  customer_id uuid not null references public.customers(id) on delete cascade,
  order_id uuid references public.orders(id) on delete set null,
  word text not null check (char_length(btrim(word)) between 1 and 120 and word ~ '\S'),
  quantity numeric(10,2) check (quantity is null or (quantity > 0 and quantity < 'Infinity'::numeric)),
  question_kind text not null check (question_kind in ('did_you_mean', 'not_sold', 'general_word')),
  offered_skus text[] not null default '{}' check (cardinality(offered_skus) <= 3),
  chosen_sku text references public.products(sku),
  status text not null default 'pending' check (status in ('pending', 'taught', 'shared', 'approved', 'dismissed', 'expired')),
  created_at timestamptz not null default now(),
  reviewed_at timestamptz,
  reviewed_by uuid
);

create index idx_word_log_message_id on public.word_log(message_id);
create index idx_word_log_customer_id on public.word_log(customer_id);
create index idx_word_log_order_id on public.word_log(order_id);
create index idx_word_log_status_created_at on public.word_log(status, created_at);

alter table public.order_lines
  add column source_word text;

alter table public.learned_aliases enable row level security;
alter table public.word_log enable row level security;

create policy authenticated_select_learned_aliases
  on public.learned_aliases for select to authenticated using (true);
create policy authenticated_select_word_log
  on public.word_log for select to authenticated using (true);

revoke all on public.learned_aliases from public, anon, authenticated;
revoke all on sequence public.learned_aliases_id_seq from public, anon, authenticated;
grant select on public.learned_aliases to authenticated;
grant all on public.learned_aliases to service_role;
grant usage, select on sequence public.learned_aliases_id_seq to service_role;

revoke all on public.word_log from public, anon, authenticated;
revoke all on sequence public.word_log_id_seq from public, anon, authenticated;
grant select on public.word_log to authenticated;
grant all on public.word_log to service_role;
grant usage, select on sequence public.word_log_id_seq to service_role;

create or replace function public.teach_word(p_word_log_id bigint, p_sku text)
returns text
language plpgsql
security invoker
set search_path = pg_catalog, public, pg_temp
as $$
declare
  v_log public.word_log%rowtype;
  v_word text;
  v_shared_sku text;
  v_account_count bigint;
  v_sku_count bigint;
begin
  select * into v_log
  from public.word_log
  where id = p_word_log_id and status = 'pending'
  for update;

  if not found then
    return 'handled';
  end if;

  if v_log.question_kind <> 'did_you_mean' then
    raise exception using errcode = '22023', message = 'cannot teach word with this question kind';
  end if;

  if p_sku is null or not exists (select 1 from public.products where sku = p_sku) then
    raise exception using errcode = '22023', message = 'invalid product sku';
  end if;

  v_word := lower(btrim(v_log.word));

  perform pg_advisory_xact_lock(hashtext('learned_aliases:' || v_word));

  if exists (
    select 1
    from public.learned_aliases
    where lower(btrim(word)) = v_word and customer_id is null
  ) then
    select sku into v_shared_sku
    from public.learned_aliases
    where lower(btrim(word)) = v_word and customer_id is null;

    if v_shared_sku = p_sku then
      update public.word_log
      set chosen_sku = p_sku,
          status = 'shared'
      where id = v_log.id;

      return 'already_shared';
    end if;

    insert into public.learned_aliases (word, sku, customer_id, source)
    values (v_word, p_sku, v_log.customer_id, 'buyer')
    on conflict (lower(btrim(word)), customer_id) where customer_id is not null
    do update set sku = excluded.sku, source = 'buyer';

    update public.word_log
    set chosen_sku = p_sku,
        status = 'taught'
    where id = v_log.id;

    return 'conflict';
  end if;

  insert into public.learned_aliases (word, sku, customer_id, source)
  values (v_word, p_sku, v_log.customer_id, 'buyer')
  on conflict (lower(btrim(word)), customer_id) where customer_id is not null
  do update set sku = excluded.sku, source = 'buyer';

  select count(distinct customer_id), count(distinct sku)
  into v_account_count, v_sku_count
  from public.learned_aliases
  where lower(btrim(word)) = v_word and customer_id is not null;

  if v_sku_count = 1 and v_account_count >= 2 then
    insert into public.learned_aliases (word, sku, customer_id, source)
    values (v_word, p_sku, null, 'auto')
    on conflict (lower(btrim(word))) where customer_id is null
    do nothing;

    update public.word_log
    set chosen_sku = p_sku,
        status = 'shared'
    where id = v_log.id;

    return 'shared';
  end if;

  update public.word_log
  set chosen_sku = p_sku,
      status = 'taught'
  where id = v_log.id;

  if v_sku_count > 1 then
    return 'conflict';
  end if;

  return 'taught';
end;
$$;

revoke all on function public.teach_word(bigint, text) from public, anon, authenticated;
grant execute on function public.teach_word(bigint, text) to service_role;

create or replace function public.review_word(p_word_log_id bigint, p_decision text, p_sku text default null)
returns text
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  v_staff_id uuid := auth.uid();
  v_log public.word_log%rowtype;
  v_word text;
begin
  if v_staff_id is null then
    raise exception using errcode = '42501', message = 'sign-in required to review a word';
  end if;

  if p_decision is null or p_decision not in ('approve', 'dismiss') then
    raise exception using errcode = '22023', message = 'invalid word review decision';
  end if;

  select * into v_log
  from public.word_log
  where id = p_word_log_id and status in ('pending', 'taught')
  for update;

  if not found then
    return 'handled';
  end if;

  if p_decision = 'dismiss' then
    update public.word_log
    set status = 'dismissed',
        reviewed_at = now(),
        reviewed_by = v_staff_id
    where id = v_log.id;

    return 'dismissed';
  end if;

  if v_log.question_kind <> 'did_you_mean' then
    raise exception using errcode = '22023', message = 'cannot approve word with this question kind';
  end if;

  if p_sku is null or not exists (select 1 from public.products where sku = p_sku) then
    raise exception using errcode = '22023', message = 'invalid product sku';
  end if;

  v_word := lower(btrim(v_log.word));

  perform pg_advisory_xact_lock(hashtext('learned_aliases:' || v_word));

  insert into public.learned_aliases (word, sku, customer_id, source, approved_by)
  values (v_word, p_sku, null, 'staff', v_staff_id)
  on conflict (lower(btrim(word))) where customer_id is null
  do update set sku = excluded.sku, source = 'staff', approved_by = excluded.approved_by;

  update public.word_log
  set chosen_sku = p_sku,
      status = 'approved',
      reviewed_at = now(),
      reviewed_by = v_staff_id
  where id = v_log.id;

  return 'approved';
end;
$$;

revoke all on function public.review_word(bigint, text, text) from public, anon, service_role;
grant execute on function public.review_word(bigint, text, text) to authenticated;

alter publication supabase_realtime add table public.word_log;
