create table public.word_corrections (
  id bigint generated always as identity primary key,
  word text not null check (word = lower(btrim(word)) and char_length(word) between 1 and 120 and word ~ '\S'),
  removed_sku text not null references public.products(sku),
  added_sku text not null references public.products(sku),
  customer_id uuid not null references public.customers(id) on delete cascade,
  order_id uuid references public.orders(id) on delete set null,
  created_at timestamptz not null default now(),
  unique (word, customer_id, order_id)
);

create index idx_word_corrections_customer_id on public.word_corrections(customer_id);
create index idx_word_corrections_order_id on public.word_corrections(order_id);
create index idx_word_corrections_word_created_at on public.word_corrections(word, created_at);

alter table public.word_corrections enable row level security;

create policy authenticated_select_word_corrections
  on public.word_corrections for select to authenticated using (true);

revoke all on public.word_corrections from public, anon, authenticated;
revoke all on sequence public.word_corrections_id_seq from public, anon, authenticated;
grant select on public.word_corrections to authenticated;
grant all on public.word_corrections to service_role;
grant usage, select on sequence public.word_corrections_id_seq to service_role;

alter table public.learned_aliases
  add column taught_at timestamptz not null default now(),
  add column stopped_at timestamptz;

create or replace function public.record_word_corrections(
  p_order_id uuid,
  p_customer_id uuid,
  p_removed text[],
  p_added text[]
)
returns int
language plpgsql
security invoker
set search_path = pg_catalog, public, pg_temp
as $$
declare
  v_added_sku text;
  v_word text;
  v_removed_sku text;
  v_row_count int;
  v_inserted int := 0;
  v_shared public.learned_aliases%rowtype;
  v_account_count bigint;
begin
  if coalesce(cardinality(p_removed), 0) = 0 or coalesce(cardinality(p_added), 0) = 0 then
    return 0;
  end if;

  v_added_sku := p_added[1];

  for v_word, v_removed_sku in
    select resolved.norm_word, resolved.sku
    from (
      select distinct on (lower(btrim(la.word)))
        lower(btrim(la.word)) as norm_word,
        la.sku
      from public.learned_aliases la
      join public.products p on p.sku = la.sku
      where p.active
        and (la.customer_id = p_customer_id or la.customer_id is null)
      order by lower(btrim(la.word)), (la.customer_id is null) asc, la.created_at desc, la.id desc
    ) resolved
    where resolved.sku = any(p_removed)
    order by resolved.norm_word
  loop
    perform pg_advisory_xact_lock(hashtext('learned_aliases:' || v_word));

    insert into public.word_corrections (word, removed_sku, added_sku, customer_id, order_id)
    values (v_word, v_removed_sku, v_added_sku, p_customer_id, p_order_id)
    on conflict (word, customer_id, order_id) do nothing;

    get diagnostics v_row_count = row_count;
    v_inserted := v_inserted + v_row_count;

    select * into v_shared
    from public.learned_aliases
    where lower(btrim(word)) = v_word and customer_id is null;

    if found and v_shared.stopped_at is null then
      select count(distinct customer_id) into v_account_count
      from (
        select customer_id, word, created_at
        from public.word_corrections
        where removed_sku = v_shared.sku
      ) wc
      where word = v_word
        and created_at > v_shared.taught_at;

      if v_account_count >= 2 then
        update public.learned_aliases
        set stopped_at = now()
        where id = v_shared.id and stopped_at is null;
      end if;
    end if;
  end loop;

  return v_inserted;
end;
$$;

revoke all on function public.record_word_corrections(uuid, uuid, text[], text[]) from public, anon, authenticated;
grant execute on function public.record_word_corrections(uuid, uuid, text[], text[]) to service_role;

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
  v_shared_taught_at timestamptz;
  v_own_taught_at timestamptz;
  v_row_taught_at timestamptz;
  v_stop_count bigint;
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

  if (p_sku = any(v_log.offered_skus)) is not true then
    raise exception using errcode = '22023', message = 'product was not offered for this word';
  end if;

  v_word := lower(btrim(v_log.word));

  perform pg_advisory_xact_lock(hashtext('learned_aliases:' || v_word));

  select sku, taught_at into v_shared_sku, v_shared_taught_at
  from public.learned_aliases
  where lower(btrim(word)) = v_word
    and customer_id is null
    and stopped_at is null;

  if found then
    select taught_at into v_own_taught_at
    from public.learned_aliases
    where lower(btrim(word)) = v_word and customer_id = v_log.customer_id;

    v_row_taught_at := coalesce(v_own_taught_at, v_shared_taught_at);

    select count(distinct order_id) into v_stop_count
    from public.word_corrections
    where word = v_word
      and customer_id = v_log.customer_id
      and created_at > v_row_taught_at;

    if v_shared_sku = p_sku and v_stop_count < 2 then
      update public.word_log
      set chosen_sku = p_sku,
          status = 'shared'
      where id = v_log.id;

      return 'already_shared';
    end if;

    insert into public.learned_aliases (word, sku, customer_id, source, taught_at)
    values (v_word, p_sku, v_log.customer_id, 'buyer', now())
    on conflict (lower(btrim(word)), customer_id) where customer_id is not null
    do update set sku = excluded.sku, source = 'buyer', taught_at = now();

    update public.word_log
    set chosen_sku = p_sku,
        status = 'taught'
    where id = v_log.id;

    if v_shared_sku <> p_sku then
      return 'conflict';
    end if;

    return 'taught';
  end if;

  insert into public.learned_aliases (word, sku, customer_id, source, taught_at)
  values (v_word, p_sku, v_log.customer_id, 'buyer', now())
  on conflict (lower(btrim(word)), customer_id) where customer_id is not null
  do update set sku = excluded.sku, source = 'buyer', taught_at = now();

  select count(distinct la.customer_id), count(distinct la.sku)
  into v_account_count, v_sku_count
  from public.learned_aliases la
  where lower(btrim(la.word)) = v_word
    and la.customer_id is not null
    and (
      select count(distinct wc.order_id)
      from public.word_corrections wc
      where wc.word = v_word
        and wc.customer_id = la.customer_id
        and wc.created_at > la.taught_at
    ) < 2;

  if v_sku_count = 1 and v_account_count >= 2 then
    insert into public.learned_aliases (word, sku, customer_id, source)
    values (v_word, p_sku, null, 'auto')
    on conflict (lower(btrim(word))) where customer_id is null
    do nothing;

    if exists (
      select 1
      from public.learned_aliases
      where lower(btrim(word)) = v_word
        and customer_id is null
        and stopped_at is null
    ) then
      update public.word_log
      set chosen_sku = p_sku,
          status = 'shared'
      where id = v_log.id;

      return 'shared';
    end if;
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

  insert into public.learned_aliases (word, sku, customer_id, source, approved_by, taught_at)
  values (v_word, p_sku, null, 'staff', v_staff_id, now())
  on conflict (lower(btrim(word))) where customer_id is null
  do update set sku = excluded.sku, source = 'staff', approved_by = excluded.approved_by, stopped_at = null, taught_at = now();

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

create or replace function public.known_words_for(p_customer_id uuid)
returns table (word text, sku text)
language sql
stable
security invoker
set search_path = public
as $$
  select distinct on (lower(btrim(la.word)))
    lower(btrim(la.word)) as word,
    la.sku
  from public.learned_aliases la
  join public.products p on p.sku = la.sku
  where p.active
    and (la.customer_id = p_customer_id or (la.customer_id is null and la.stopped_at is null))
    and (
      select count(distinct wc.order_id)
      from public.word_corrections wc
      where wc.word = lower(btrim(la.word))
        and wc.customer_id = p_customer_id
        and wc.created_at > coalesce(
          (
            select own.taught_at
            from public.learned_aliases own
            where lower(btrim(own.word)) = lower(btrim(la.word))
              and own.customer_id = p_customer_id
          ),
          la.taught_at
        )
    ) < 2
  order by lower(btrim(la.word)), (la.customer_id is null) asc, la.created_at desc, la.id desc;
$$;

revoke all on function public.known_words_for(uuid) from public, anon, authenticated;
grant execute on function public.known_words_for(uuid) to service_role, authenticated;

create or replace function public.word_accounts(p_words text[])
returns table (word text, customer_id uuid, sku text)
language sql
stable
security invoker
set search_path = public
as $$
  select kw.word, c.id as customer_id, kw.sku
  from public.customers c
  cross join lateral public.known_words_for(c.id) kw
  where kw.word = any(
    select lower(btrim(w))
    from unnest(coalesce(p_words, '{}'::text[])) as w
  );
$$;

revoke all on function public.word_accounts(text[]) from public, anon;
grant execute on function public.word_accounts(text[]) to authenticated, service_role;
