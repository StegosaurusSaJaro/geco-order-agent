alter table orders
  add column out_for_delivery_at timestamptz,
  add column delivered_at timestamptz,
  add column out_for_delivery_notice_sent_at timestamptz,
  add column delivered_notice_sent_at timestamptz;

create or replace function public.set_delivery_step(p_order_id uuid, p_step text)
returns text
language plpgsql
security invoker
set search_path = public
as $$
declare
  v_status order_status;
  v_out_at timestamptz;
begin
  if p_order_id is null then
    raise exception using errcode = '22023', message = 'order id required';
  end if;

  if p_step is null or p_step not in ('out_for_delivery', 'delivered') then
    raise exception using errcode = '22023', message = 'invalid delivery step';
  end if;

  select status, out_for_delivery_at into v_status, v_out_at
  from orders
  where id = p_order_id
  for update;

  if not found then
    return 'not_found';
  end if;

  if v_status = 'fulfilled' then
    return 'already_delivered';
  end if;

  if v_status <> 'confirmed' then
    return 'not_confirmed';
  end if;

  if p_step = 'out_for_delivery' then
    if v_out_at is not null then
      return 'already_out';
    end if;
    update orders
    set out_for_delivery_at = now(), updated_at = now()
    where id = p_order_id;
    return 'out_for_delivery';
  end if;

  if v_out_at is null then
    return 'not_out';
  end if;

  update orders
  set status = 'fulfilled', delivered_at = now(), updated_at = now()
  where id = p_order_id;
  return 'delivered';
end;
$$;

revoke all on function public.set_delivery_step(uuid, text) from public;
revoke all on function public.set_delivery_step(uuid, text) from anon;
grant execute on function public.set_delivery_step(uuid, text) to authenticated;
