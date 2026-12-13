alter table public.products
  add column cost numeric(10,2)
    constraint products_cost_nonneg check (cost is null or (cost >= 0 and cost < 'Infinity'::numeric)),
  add column min_stock numeric(10,2) not null default 0
    constraint products_min_stock_nonneg check (min_stock >= 0 and min_stock < 'Infinity'::numeric),
  add column pack_size int not null default 1
    constraint products_pack_size_pos check (pack_size >= 1),
  add column supplier text,
  add column supplier_days int
    constraint products_supplier_days_nonneg check (supplier_days is null or supplier_days >= 0);

create table public.events (
  id bigint generated always as identity primary key,
  name text not null check (char_length(trim(name)) between 1 and 120),
  starts_on date not null,
  ends_on date not null,
  sales_rise_from date not null,
  sales_rise_to date not null,
  multiplier numeric(5,2) not null check (multiplier > 0 and multiplier < 'Infinity'::numeric),
  affected_skus text[] not null default '{}',
  created_at timestamptz not null default now(),
  created_by uuid,
  constraint events_date_order check (ends_on >= starts_on),
  constraint events_rise_order check (sales_rise_to >= sales_rise_from)
);

alter table public.events enable row level security;
create policy authenticated_select_events on public.events for select to authenticated using (true);

revoke all on public.events from public, anon, authenticated;
revoke all on sequence public.events_id_seq from public, anon, authenticated;
grant select on public.events to authenticated;
grant all on public.events to service_role;
grant usage, select on sequence public.events_id_seq to service_role;

create table public.offers (
  id bigint generated always as identity primary key,
  sku text not null references public.products(sku),
  discount_pct numeric(5,2) not null check (discount_pct > 0 and discount_pct < 100),
  starts_at timestamptz not null,
  ends_at timestamptz not null,
  min_completed_orders int not null default 0 check (min_completed_orders >= 0),
  active boolean not null default true,
  created_at timestamptz not null default now(),
  created_by uuid,
  constraint offers_window_order check (ends_at > starts_at)
);

create index idx_offers_sku_window on public.offers (sku, starts_at, ends_at);

alter table public.offers enable row level security;
create policy authenticated_select_offers on public.offers for select to authenticated using (true);

revoke all on public.offers from public, anon, authenticated;
revoke all on sequence public.offers_id_seq from public, anon, authenticated;
grant select on public.offers to authenticated;
grant all on public.offers to service_role;
grant usage, select on sequence public.offers_id_seq to service_role;

alter table public.customers
  add column follow_ups_stopped_at timestamptz;

create table public.follow_ups (
  id bigint generated always as identity primary key,
  customer_id uuid not null references public.customers(id),
  order_id uuid references public.orders(id),
  offer_id bigint references public.offers(id),
  kind text not null check (kind in ('reminder', 'offer')),
  claimed_at timestamptz,
  sent_at timestamptz,
  created_at timestamptz not null default now()
);

create index idx_follow_ups_customer_created on public.follow_ups (customer_id, created_at);
create index idx_follow_ups_order_id on public.follow_ups (order_id);
create index idx_follow_ups_offer_id on public.follow_ups (offer_id);

alter table public.follow_ups enable row level security;
create policy authenticated_select_follow_ups on public.follow_ups for select to authenticated using (true);

revoke all on public.follow_ups from public, anon, authenticated;
revoke all on sequence public.follow_ups_id_seq from public, anon, authenticated;
grant select on public.follow_ups to authenticated;
grant all on public.follow_ups to service_role;
grant usage, select on sequence public.follow_ups_id_seq to service_role;

alter table public.order_lines
  add column offer_id bigint references public.offers(id);

create index idx_order_lines_offer_id on public.order_lines (offer_id);

create or replace function public.save_offer(
  p_sku text,
  p_discount_pct numeric,
  p_starts_at timestamptz,
  p_ends_at timestamptz,
  p_min_completed_orders int default 0
)
returns bigint
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  v_staff_id uuid := auth.uid();
  v_cost numeric(10,2);
  v_discount_pct numeric;
  v_floor numeric(10,2);
  v_tier_count bigint;
  v_offer_id bigint;
begin
  if v_staff_id is null then
    raise exception using errcode = '42501', message = 'sign-in required to save an offer';
  end if;

  if p_sku is null then
    raise exception using errcode = '22023', message = 'product sku required';
  end if;

  select cost into v_cost
  from public.products
  where sku = p_sku;

  if not found then
    raise exception using errcode = '22023', message = 'unknown product';
  end if;

  if v_cost is null then
    raise exception using errcode = '22023', message = 'product cost required to save an offer';
  end if;

  v_discount_pct := round(p_discount_pct, 2);

  if v_discount_pct is null or not (v_discount_pct > 0 and v_discount_pct < 100) then
    raise exception using errcode = '22023', message = 'invalid discount percent';
  end if;

  if p_starts_at is null or p_ends_at is null or p_ends_at <= p_starts_at then
    raise exception using errcode = '22023', message = 'invalid offer window';
  end if;

  if p_min_completed_orders is null or p_min_completed_orders < 0 then
    raise exception using errcode = '22023', message = 'invalid minimum completed orders';
  end if;

  v_floor := ceil(v_cost * 105) / 100;

  select count(*) into v_tier_count
  from public.tiers;

  if v_tier_count = 0 then
    raise exception using errcode = '22023', message = 'no tiers configured';
  end if;

  if exists (
    select 1
    from public.tiers t
    left join public.tier_prices tp
      on tp.tier_id = t.id and tp.sku = p_sku
    where tp.unit_price is null
       or round(tp.unit_price * (1 - v_discount_pct / 100.0), 2) < v_floor
  ) then
    raise exception using errcode = '22023', message = 'offer price below cost plus 5%';
  end if;

  insert into public.offers (sku, discount_pct, starts_at, ends_at, min_completed_orders, created_by)
  values (p_sku, v_discount_pct, p_starts_at, p_ends_at, p_min_completed_orders, v_staff_id)
  returning id into v_offer_id;

  return v_offer_id;
end;
$$;

revoke all on function public.save_offer(text, numeric, timestamptz, timestamptz, int) from public, anon, service_role;
grant execute on function public.save_offer(text, numeric, timestamptz, timestamptz, int) to authenticated;
