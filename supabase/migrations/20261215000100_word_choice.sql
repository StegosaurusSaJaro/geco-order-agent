alter table public.word_log
  add column buyer_unit text not null default '',
  add column listed boolean not null default true;

update public.word_log set listed = false where status <> 'pending';

alter table public.word_log
  drop constraint word_log_status_check,
  add constraint word_log_status_check
    check (status in ('pending', 'taught', 'shared', 'approved', 'dismissed', 'expired', 'chosen'));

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

  if (p_sku = any(v_log.offered_skus)) is not true then
    raise exception using errcode = '22023', message = 'product was not offered for this word';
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
