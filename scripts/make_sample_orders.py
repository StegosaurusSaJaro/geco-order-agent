from pathlib import Path

OUTPUT = Path(__file__).resolve().parents[1] / "supabase" / "capstone_orders.sql"

WINDOWS = (("2025-12-01", "2025-12-31"), ("2026-06-01", "2026-12-19"))
QUIET_FROM = "2026-11-30"
QUIET_ACCOUNTS = (
    "10000000-0000-4000-8000-000000000004",
    "10000000-0000-4000-8000-000000000008",
    "10000000-0000-4000-8000-000000000101",
    "10000000-0000-4000-8000-000000000102",
)
FULFILLED_BEFORE = "2026-11-16"
WEEK_DAYS = 7
MAX_DAY_OFFSET = 4
QTY_MIN = 2
QTY_MAX = 4
SKIP_ONE_IN = 4
WORK_START_HOUR = 8
WORK_HOURS = 9
LOCAL_TIME_ZONE = "Asia/Manila"
LINE_VERSION = 1
QTY_SPREAD = 3
CHRISTMAS_RISE = "1.45"
CHRISTMAS_RISE_DAYS = ("2025-12-15", "2025-12-31")
CHRISTMAS_SKUS = ("DRY-CRM-1L", "DRY-BTR-250", "DRG-CHOC-1K", "COF-ARB-1K", "SAU-CAR-750", "PKG-CUP12-50")

BUYER_SKUS = {
    "10000000-0000-4000-8000-000000000001": ("COF-ARB-1K", "DRY-WHL-1L", "PKG-CUP8-50", "PKG-LID-50"),
    "10000000-0000-4000-8000-000000000002": ("COF-ETH-1K", "COF-ARB-1K", "DRY-OAT-1L", "SAU-VAN-750"),
    "10000000-0000-4000-8000-000000000003": ("COF-DCF-1K", "DRY-SOY-1L", "SAU-CAR-750", "PKG-CUP12-50"),
    "10000000-0000-4000-8000-000000000004": ("DRG-FLR-5K", "DRG-PAS-5K", "SAU-TOM-2K", "DRY-EGG-30"),
    "10000000-0000-4000-8000-000000000005": ("DRG-RIC-5K", "SAU-OLI-1L", "DRY-YOG-1K", "DRG-SGR-5K"),
    "10000000-0000-4000-8000-000000000006": ("DRY-CRM-1L", "DRY-BTR-250", "DRG-BRS-5K", "SAU-BAL-500"),
    "10000000-0000-4000-8000-000000000007": ("DRY-ALM-1L", "COF-EAR-1K", "DRG-CHOC-1K", "PKG-NAP-50"),
    "10000000-0000-4000-8000-000000000008": ("COF-MAT-1K", "DRG-OAT-5K", "SAU-HNY-1L", "PKG-BOX-50"),
    "10000000-0000-4000-8000-000000000101": ("DRY-OAT-1L", "COF-ARB-1K", "DRY-WHL-1L", "PKG-CUP12-50"),
    "10000000-0000-4000-8000-000000000102": ("DRY-CRM-1L", "COF-ARB-1K", "DRG-CHOC-1K", "SAU-OLI-1L"),
}

HASH = "((('x' || substr(md5({text}), 1, 8))::bit(32)::bigint) % {modulus})::int"
CHAT_ID_BASE = 1000000


def stable_hash(text, modulus):
    return HASH.format(text=text, modulus=modulus)


def render():
    buyer_rows = ",\n".join(
        f"  ('{customer}'::uuid, '{sku}', {position})"
        for customer, skus in BUYER_SKUS.items()
        for position, sku in enumerate(skus, start=1)
    )
    window_selects = "\n  union all\n".join(
        f"  select generate_series('{start}'::date, '{end}'::date, interval '{WEEK_DAYS} days')::date, '{end}'::date"
        for start, end in WINDOWS
    )
    first_day = WINDOWS[0][0]
    qty_span = QTY_MAX - QTY_MIN + 1
    rise_skus = ", ".join(f"'{sku}'" for sku in CHRISTMAS_SKUS)
    rise_start, rise_end = CHRISTMAS_RISE_DAYS
    quiet_ids = ", ".join(f"'{customer}'" for customer in QUIET_ACCOUNTS)
    return f"""begin;

create temp table sample_buyers (customer_id uuid, sku text, position int) on commit drop;
insert into sample_buyers values
{buyer_rows};

insert into public.conversations (id, customer_id, telegram_chat_id, created_at)
select md5('sample-conversation|' || customer_id)::uuid, customer_id,
  -({CHAT_ID_BASE} + {stable_hash("customer_id::text", CHAT_ID_BASE)}), '{first_day}'::timestamptz
from (select distinct customer_id from sample_buyers) b
where exists (select 1 from public.customers c where c.id = b.customer_id)
on conflict (id) do nothing;

create temp table sample_orders on commit drop as
select md5('sample-order|' || b.customer_id || '|' || w.day)::uuid as id, b.customer_id,
  md5('sample-conversation|' || b.customer_id)::uuid as conversation_id,
  ((w.day + {stable_hash("b.customer_id::text", MAX_DAY_OFFSET)})::timestamp
    + interval '{WORK_START_HOUR} hours' + {stable_hash("b.customer_id::text || w.day::text", WORK_HOURS)} * interval '1 hour')
    at time zone '{LOCAL_TIME_ZONE}' as created_at
from (select distinct customer_id from sample_buyers) b
cross join (
{window_selects}
) as w(day, last_day)
where exists (select 1 from public.customers c where c.id = b.customer_id)
  and w.day + {stable_hash("b.customer_id::text", MAX_DAY_OFFSET)}
    <= case when b.customer_id in ({quiet_ids}) then least(w.last_day, '{QUIET_FROM}'::date) else w.last_day end;

create temp table sample_medians on commit drop as
select kind, sku, round(percentile_cont(0.5) within group (order by order_qty)::numeric) as median_qty
from (
  select c.kind, ol.sku, sum(ol.quantity) as order_qty
  from public.orders o
  join public.customers c on c.id = o.customer_id
  join public.order_lines ol on ol.order_id = o.id and ol.version = {LINE_VERSION}
  where o.status in ('confirmed', 'fulfilled') and coalesce(o.po_number, '') not like 'SAMPLE-%'
  group by o.id, c.kind, ol.sku
) history
group by kind, sku;

create temp table sample_lines on commit drop as
select line_no, order_id, sku, unit_code, unit_price,
  case when sku in ({rise_skus})
      and (created_at at time zone '{LOCAL_TIME_ZONE}')::date between '{rise_start}'::date and '{rise_end}'::date
    then round(base_quantity * {CHRISTMAS_RISE}::numeric) else base_quantity end as quantity
from (
  select row_number() over (partition by o.id order by b.position) as line_no, o.id as order_id, o.created_at, b.sku, p.unit_code,
    tp.unit_price,
    case when m.median_qty is null then {QTY_MIN} + {stable_hash("b.customer_id::text || b.sku", qty_span)}
      else greatest(1, m.median_qty + {stable_hash("b.customer_id::text || b.sku", QTY_SPREAD)} - 1) end as base_quantity
  from sample_orders o
  join sample_buyers b on b.customer_id = o.customer_id
  join public.customers c on c.id = o.customer_id
  join public.products p on p.sku = b.sku and p.active
  join public.tier_prices tp on tp.sku = p.sku and tp.tier_id = c.tier_id
  left join sample_medians m on m.kind = c.kind and m.sku = b.sku
  where b.position = 1 or {stable_hash("o.id::text || b.sku", SKIP_ONE_IN)} <> 0
) base;

insert into public.orders (id, customer_id, conversation_id, status, source, po_number, version, currency, total,
  review_reasons, confirmed_at, receipt_sent_at, created_at, updated_at)
select o.id, o.customer_id, o.conversation_id,
  case when o.created_at < '{FULFILLED_BEFORE}'::timestamptz then 'fulfilled' else 'confirmed' end::public.order_status,
  'text', 'SAMPLE-' || to_char(o.created_at, 'YYYYMMDD'), 1, 'USD',
  (select sum(l.unit_price * l.quantity) from sample_lines l where l.order_id = o.id), '{{}}',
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
"""


if __name__ == "__main__":
    OUTPUT.write_bytes(render().encode("utf-8"))
