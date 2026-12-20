begin;

create temp table sample_buyers (customer_id uuid, sku text, position int) on commit drop;
insert into sample_buyers values
  ('10000000-0000-4000-8000-000000000001'::uuid, 'COF-ARB-1K', 1),
  ('10000000-0000-4000-8000-000000000001'::uuid, 'DRY-WHL-1L', 2),
  ('10000000-0000-4000-8000-000000000001'::uuid, 'PKG-CUP8-50', 3),
  ('10000000-0000-4000-8000-000000000001'::uuid, 'PKG-LID-50', 4),
  ('10000000-0000-4000-8000-000000000002'::uuid, 'COF-ETH-1K', 1),
  ('10000000-0000-4000-8000-000000000002'::uuid, 'COF-ARB-1K', 2),
  ('10000000-0000-4000-8000-000000000002'::uuid, 'DRY-OAT-1L', 3),
  ('10000000-0000-4000-8000-000000000002'::uuid, 'SAU-VAN-750', 4),
  ('10000000-0000-4000-8000-000000000003'::uuid, 'COF-DCF-1K', 1),
  ('10000000-0000-4000-8000-000000000003'::uuid, 'DRY-SOY-1L', 2),
  ('10000000-0000-4000-8000-000000000003'::uuid, 'SAU-CAR-750', 3),
  ('10000000-0000-4000-8000-000000000003'::uuid, 'PKG-CUP12-50', 4),
  ('10000000-0000-4000-8000-000000000004'::uuid, 'DRG-FLR-5K', 1),
  ('10000000-0000-4000-8000-000000000004'::uuid, 'DRG-PAS-5K', 2),
  ('10000000-0000-4000-8000-000000000004'::uuid, 'SAU-TOM-2K', 3),
  ('10000000-0000-4000-8000-000000000004'::uuid, 'DRY-EGG-30', 4),
  ('10000000-0000-4000-8000-000000000005'::uuid, 'DRG-RIC-5K', 1),
  ('10000000-0000-4000-8000-000000000005'::uuid, 'SAU-OLI-1L', 2),
  ('10000000-0000-4000-8000-000000000005'::uuid, 'DRY-YOG-1K', 3),
  ('10000000-0000-4000-8000-000000000005'::uuid, 'DRG-SGR-5K', 4),
  ('10000000-0000-4000-8000-000000000006'::uuid, 'DRY-CRM-1L', 1),
  ('10000000-0000-4000-8000-000000000006'::uuid, 'DRY-BTR-250', 2),
  ('10000000-0000-4000-8000-000000000006'::uuid, 'DRG-BRS-5K', 3),
  ('10000000-0000-4000-8000-000000000006'::uuid, 'SAU-BAL-500', 4),
  ('10000000-0000-4000-8000-000000000007'::uuid, 'DRY-ALM-1L', 1),
  ('10000000-0000-4000-8000-000000000007'::uuid, 'COF-EAR-1K', 2),
  ('10000000-0000-4000-8000-000000000007'::uuid, 'DRG-CHOC-1K', 3),
  ('10000000-0000-4000-8000-000000000007'::uuid, 'PKG-NAP-50', 4),
  ('10000000-0000-4000-8000-000000000008'::uuid, 'COF-MAT-1K', 1),
  ('10000000-0000-4000-8000-000000000008'::uuid, 'DRG-OAT-5K', 2),
  ('10000000-0000-4000-8000-000000000008'::uuid, 'SAU-HNY-1L', 3),
  ('10000000-0000-4000-8000-000000000008'::uuid, 'PKG-BOX-50', 4),
  ('10000000-0000-4000-8000-000000000101'::uuid, 'DRY-OAT-1L', 1),
  ('10000000-0000-4000-8000-000000000101'::uuid, 'COF-ARB-1K', 2),
  ('10000000-0000-4000-8000-000000000101'::uuid, 'DRY-WHL-1L', 3),
  ('10000000-0000-4000-8000-000000000101'::uuid, 'PKG-CUP12-50', 4),
  ('10000000-0000-4000-8000-000000000102'::uuid, 'DRY-CRM-1L', 1),
  ('10000000-0000-4000-8000-000000000102'::uuid, 'COF-ARB-1K', 2),
  ('10000000-0000-4000-8000-000000000102'::uuid, 'DRG-CHOC-1K', 3),
  ('10000000-0000-4000-8000-000000000102'::uuid, 'SAU-OLI-1L', 4);

insert into public.conversations (id, customer_id, telegram_chat_id, created_at)
select md5('sample-conversation|' || customer_id)::uuid, customer_id,
  -(1000000 + ((('x' || substr(md5(customer_id::text), 1, 8))::bit(32)::bigint) % 1000000)::int), '2025-12-01'::timestamptz
from (select distinct customer_id from sample_buyers) b
where exists (select 1 from public.customers c where c.id = b.customer_id)
on conflict (id) do nothing;

create temp table sample_orders on commit drop as
select md5('sample-order|' || b.customer_id || '|' || w.day)::uuid as id, b.customer_id,
  md5('sample-conversation|' || b.customer_id)::uuid as conversation_id,
  ((w.day + ((('x' || substr(md5(b.customer_id::text), 1, 8))::bit(32)::bigint) % 4)::int)::timestamp
    + interval '8 hours' + ((('x' || substr(md5(b.customer_id::text || w.day::text), 1, 8))::bit(32)::bigint) % 9)::int * interval '1 hour')
    at time zone 'Asia/Manila' as created_at
from (select distinct customer_id from sample_buyers) b
cross join (
  select generate_series('2025-12-01'::date, '2025-12-31'::date, interval '7 days')::date, '2025-12-31'::date
  union all
  select generate_series('2026-06-01'::date, '2026-12-19'::date, interval '7 days')::date, '2026-12-19'::date
) as w(day, last_day)
where exists (select 1 from public.customers c where c.id = b.customer_id)
  and w.day + ((('x' || substr(md5(b.customer_id::text), 1, 8))::bit(32)::bigint) % 4)::int
    <= case when b.customer_id in ('10000000-0000-4000-8000-000000000004', '10000000-0000-4000-8000-000000000008', '10000000-0000-4000-8000-000000000101', '10000000-0000-4000-8000-000000000102') then least(w.last_day, '2026-11-30'::date) else w.last_day end;

create temp table sample_medians on commit drop as
select kind, sku, round(percentile_cont(0.5) within group (order by order_qty)::numeric) as median_qty
from (
  select c.kind, ol.sku, sum(ol.quantity) as order_qty
  from public.orders o
  join public.customers c on c.id = o.customer_id
  join public.order_lines ol on ol.order_id = o.id and ol.version = 1
  where o.status in ('confirmed', 'fulfilled') and coalesce(o.po_number, '') not like 'SAMPLE-%'
  group by o.id, c.kind, ol.sku
) history
group by kind, sku;

create temp table sample_lines on commit drop as
select line_no, order_id, sku, unit_code, unit_price,
  case when sku in ('DRY-CRM-1L', 'DRY-BTR-250', 'DRG-CHOC-1K', 'COF-ARB-1K', 'SAU-CAR-750', 'PKG-CUP12-50')
      and (created_at at time zone 'Asia/Manila')::date between '2025-12-15'::date and '2025-12-31'::date
    then round(base_quantity * 1.45::numeric) else base_quantity end as quantity
from (
  select row_number() over (partition by o.id order by b.position) as line_no, o.id as order_id, o.created_at, b.sku, p.unit_code,
    tp.unit_price,
    case when m.median_qty is null then 2 + ((('x' || substr(md5(b.customer_id::text || b.sku), 1, 8))::bit(32)::bigint) % 3)::int
      else greatest(1, m.median_qty + ((('x' || substr(md5(b.customer_id::text || b.sku), 1, 8))::bit(32)::bigint) % 3)::int - 1) end as base_quantity
  from sample_orders o
  join sample_buyers b on b.customer_id = o.customer_id
  join public.customers c on c.id = o.customer_id
  join public.products p on p.sku = b.sku and p.active
  join public.tier_prices tp on tp.sku = p.sku and tp.tier_id = c.tier_id
  left join sample_medians m on m.kind = c.kind and m.sku = b.sku
  where b.position = 1 or ((('x' || substr(md5(o.id::text || b.sku), 1, 8))::bit(32)::bigint) % 4)::int <> 0
) base;

insert into public.orders (id, customer_id, conversation_id, status, source, po_number, version, currency, total,
  review_reasons, confirmed_at, receipt_sent_at, created_at, updated_at)
select o.id, o.customer_id, o.conversation_id,
  case when o.created_at < '2026-11-16'::timestamptz then 'fulfilled' else 'confirmed' end::public.order_status,
  'text', 'SAMPLE-' || to_char(o.created_at, 'YYYYMMDD'), 1, 'USD',
  (select sum(l.unit_price * l.quantity) from sample_lines l where l.order_id = o.id), '{}',
  o.created_at + interval '5 minutes', o.created_at + interval '6 minutes', o.created_at, o.created_at + interval '5 minutes'
from sample_orders o
where exists (select 1 from sample_lines l where l.order_id = o.id)
on conflict (id) do update set total = excluded.total
where public.orders.po_number like 'SAMPLE-%' and public.orders.total is distinct from excluded.total;

insert into public.order_lines (order_id, version, line_no, sku, quantity, unit_code, unit_price, line_total)
select order_id, 1, line_no, sku, quantity, unit_code, unit_price, unit_price * quantity
from sample_lines
on conflict (order_id, version, line_no) do update set quantity = excluded.quantity, line_total = excluded.line_total
where public.order_lines.quantity is distinct from excluded.quantity
  or public.order_lines.line_total is distinct from excluded.line_total;

commit;
