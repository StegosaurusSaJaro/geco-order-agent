create or replace function public.draft_supplier_order(
  p_job_id bigint,
  p_lines jsonb,
  p_supplier text default null
)
returns bigint
language plpgsql
security invoker
set search_path = pg_catalog, public, pg_temp
as $$
declare
  v_elem jsonb;
  v_sku text;
  v_packs_num numeric;
  v_skus text[] := '{}';
  v_locked_count int;
  v_order_id bigint;
  v_job_status text;
begin
  perform pg_advisory_xact_lock_shared(hashtext('team_settings:agents_paused'));

  if (select agents_paused from public.team_settings) then
    raise exception using errcode = '55000', message = 'agents are paused';
  end if;

  select status into v_job_status
  from public.jobs
  where id = p_job_id
  for share;

  if not found then
    raise exception using errcode = '22023', message = 'unknown job';
  end if;

  if v_job_status <> 'running' then
    raise exception using errcode = '55000', message = 'job is not running';
  end if;

  if p_lines is null or jsonb_typeof(p_lines) <> 'array' or jsonb_array_length(p_lines) = 0 then
    raise exception using errcode = '22023', message = 'order lines required';
  end if;

  for v_elem in select * from jsonb_array_elements(p_lines)
  loop
    if jsonb_typeof(v_elem) is distinct from 'object'
       or jsonb_typeof(v_elem->'sku') is distinct from 'string'
       or nullif(trim(v_elem->>'sku'), '') is null
       or jsonb_typeof(v_elem->'packs') is distinct from 'number' then
      raise exception using errcode = '22023', message = 'invalid order line';
    end if;

    v_sku := trim(v_elem->>'sku');
    v_packs_num := (v_elem->>'packs')::numeric;

    if v_packs_num <= 0 or v_packs_num <> trunc(v_packs_num) or v_packs_num > 2147483647 then
      raise exception using errcode = '22023', message = 'drafted packs must be a positive integer';
    end if;

    if v_sku = any(v_skus) then
      raise exception using errcode = '22023', message = 'duplicate sku in order lines';
    end if;

    v_skus := array_append(v_skus, v_sku);
  end loop;

  perform 1
  from public.products p
  where p.sku = any(v_skus)
  order by p.sku
  for update;

  get diagnostics v_locked_count = row_count;
  if v_locked_count <> array_length(v_skus, 1) then
    raise exception using errcode = '22023', message = 'unknown product sku';
  end if;

  if exists (
    select 1
    from public.supplier_order_lines sol
    join public.supplier_orders so on so.id = sol.supplier_order_id
    where so.status = 'waiting'
      and sol.sku = any(v_skus)
  ) then
    raise exception using errcode = '55000', message = 'product already on a waiting supplier order';
  end if;

  insert into public.supplier_orders (job_id, supplier)
  values (p_job_id, nullif(trim(p_supplier), ''))
  returning id into v_order_id;

  insert into public.supplier_order_lines (supplier_order_id, sku, pack_size, drafted_packs)
  select
    v_order_id,
    p.sku,
    p.pack_size,
    (l.elem->>'packs')::numeric::int
  from jsonb_array_elements(p_lines) as l(elem)
  join public.products p on p.sku = trim(l.elem->>'sku');

  return v_order_id;
end;
$$;

create or replace function public.review_supplier_order(
  p_order_id bigint,
  p_decision text,
  p_lines jsonb default null
)
returns text
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  v_staff_id uuid := auth.uid();
  v_order public.supplier_orders%rowtype;
  v_elem jsonb;
  v_sku text;
  v_packs_num numeric;
  v_skus text[] := '{}';
  v_has_positive boolean := false;
  v_expected_count int;
  v_matched_count int;
begin
  if v_staff_id is null then
    raise exception using errcode = '42501', message = 'sign-in required to review a supplier order';
  end if;

  if p_decision is null or p_decision not in ('approve', 'reject') then
    raise exception using errcode = '22023', message = 'invalid supplier order decision';
  end if;

  select * into v_order
  from public.supplier_orders
  where id = p_order_id
  for update;

  if not found then
    raise exception using errcode = '22023', message = 'unknown supplier order';
  end if;

  if v_order.status <> 'waiting' then
    raise exception using errcode = '55000', message = 'supplier order already decided';
  end if;

  if p_decision = 'reject' then
    update public.supplier_orders
    set status = 'rejected',
        decided_at = now(),
        decided_by = v_staff_id
    where id = p_order_id;

    return 'rejected';
  end if;

  if p_lines is null or jsonb_typeof(p_lines) <> 'array' or jsonb_array_length(p_lines) = 0 then
    raise exception using errcode = '22023', message = 'approved lines required';
  end if;

  for v_elem in select * from jsonb_array_elements(p_lines)
  loop
    if jsonb_typeof(v_elem) is distinct from 'object'
       or jsonb_typeof(v_elem->'sku') is distinct from 'string'
       or nullif(trim(v_elem->>'sku'), '') is null
       or jsonb_typeof(v_elem->'packs') is distinct from 'number' then
      raise exception using errcode = '22023', message = 'invalid approved line';
    end if;

    v_sku := trim(v_elem->>'sku');
    v_packs_num := (v_elem->>'packs')::numeric;

    if v_packs_num < 0 or v_packs_num <> trunc(v_packs_num) or v_packs_num > 2147483647 then
      raise exception using errcode = '22023', message = 'approved packs must be a non-negative integer';
    end if;

    if v_packs_num > 0 then
      v_has_positive := true;
    end if;

    if v_sku = any(v_skus) then
      raise exception using errcode = '22023', message = 'duplicate sku in approved lines';
    end if;

    v_skus := array_append(v_skus, v_sku);
  end loop;

  if not v_has_positive then
    raise exception using errcode = '22023', message = 'approved order must have at least one pack';
  end if;

  select count(*) into v_expected_count
  from public.supplier_order_lines
  where supplier_order_id = p_order_id;

  select count(*) into v_matched_count
  from public.supplier_order_lines
  where supplier_order_id = p_order_id
    and sku = any(v_skus);

  if v_expected_count <> array_length(v_skus, 1) or v_matched_count <> v_expected_count then
    raise exception using errcode = '22023', message = 'approved lines must match order lines';
  end if;

  update public.supplier_order_lines sol
  set approved_packs = (l.elem->>'packs')::numeric::int
  from jsonb_array_elements(p_lines) as l(elem)
  where sol.supplier_order_id = p_order_id
    and sol.sku = trim(l.elem->>'sku');

  update public.supplier_orders
  set status = 'sent',
      decided_at = now(),
      decided_by = v_staff_id
  where id = p_order_id;

  return 'sent';
end;
$$;

revoke all on function public.draft_supplier_order(bigint, jsonb, text) from public, anon, authenticated;
grant execute on function public.draft_supplier_order(bigint, jsonb, text) to service_role;
revoke all on function public.review_supplier_order(bigint, text, jsonb) from public, anon, service_role;
grant execute on function public.review_supplier_order(bigint, text, jsonb) to authenticated;
