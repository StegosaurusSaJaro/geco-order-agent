begin;

update public.products as p
set
  cost = v.cost,
  min_stock = v.min_stock,
  pack_size = v.pack_size,
  supplier = v.supplier,
  supplier_days = v.supplier_days
from (
  values
    ('DRY-OAT-1L', 17.00::numeric(10,2), 30.00::numeric(10,2), 12, 'Nordic Oat Co.', 3),
    ('DRY-WHL-1L', 13.50::numeric(10,2), 30.00::numeric(10,2), 12, 'Valley Crest Dairy', 2),
    ('DRY-ALM-1L', 18.00::numeric(10,2), 20.00::numeric(10,2), 12, 'Nordic Oat Co.', 3),
    ('DRY-SOY-1L', 14.50::numeric(10,2), 20.00::numeric(10,2), 12, 'Nordic Oat Co.', 3),
    ('DRY-CRM-1L', 26.00::numeric(10,2), 18.00::numeric(10,2), 12, 'Valley Crest Dairy', 2),
    ('DRY-BTR-250', 14.20::numeric(10,2), 15.00::numeric(10,2), 6, 'Valley Crest Dairy', 2),
    ('DRY-EGG-30', 6.00::numeric(10,2), 15.00::numeric(10,2), 1, 'Sunrise Poultry Farms', 1),
    ('DRY-YOG-1K', 19.00::numeric(10,2), 8.00::numeric(10,2), 6, 'Valley Crest Dairy', 2),
    ('COF-ARB-1K', 14.50::numeric(10,2), 35.00::numeric(10,2), 1, 'Highland Roasters Supply', 4),
    ('COF-ETH-1K', 18.00::numeric(10,2), 15.00::numeric(10,2), 1, 'Highland Roasters Supply', 5),
    ('COF-DCF-1K', 16.00::numeric(10,2), 12.00::numeric(10,2), 1, 'Highland Roasters Supply', 5),
    ('COF-MAT-1K', 42.00::numeric(10,2), 15.00::numeric(10,2), 1, 'Kyoto Leaf Imports', 7),
    ('COF-CHA-1K', 21.50::numeric(10,2), 6.00::numeric(10,2), 6, 'Spice Route Beverages', 4),
    ('COF-EAR-1K', 13.00::numeric(10,2), 12.00::numeric(10,2), 1, 'Kyoto Leaf Imports', 7),
    ('COF-COC-1K', 11.00::numeric(10,2), 15.00::numeric(10,2), 1, 'Spice Route Beverages', 4),
    ('COF-CLD-1L', 27.00::numeric(10,2), 9.00::numeric(10,2), 6, 'Highland Roasters Supply', 4),
    ('DRG-FLR-5K', 6.80::numeric(10,2), 25.00::numeric(10,2), 1, 'Golden Mill Provisions', 3),
    ('DRG-SGR-5K', 6.00::numeric(10,2), 25.00::numeric(10,2), 1, 'Golden Mill Provisions', 3),
    ('DRG-BRS-5K', 8.20::numeric(10,2), 15.00::numeric(10,2), 1, 'Golden Mill Provisions', 3),
    ('DRG-OAT-5K', 8.50::numeric(10,2), 15.00::numeric(10,2), 1, 'Golden Mill Provisions', 3),
    ('DRG-PAS-5K', 9.60::numeric(10,2), 20.00::numeric(10,2), 1, 'Mediterranean Pantry', 5),
    ('DRG-RIC-5K', 11.80::numeric(10,2), 18.00::numeric(10,2), 1, 'Mediterranean Pantry', 5),
    ('DRG-ALM-1K', 9.50::numeric(10,2), 10.00::numeric(10,2), 1, 'Golden Mill Provisions', 3),
    ('DRG-CHOC-1K', 13.00::numeric(10,2), 20.00::numeric(10,2), 1, 'Mediterranean Pantry', 5),
    ('SAU-VAN-750', 6.50::numeric(10,2), 25.00::numeric(10,2), 6, 'Botanical Syrups Ltd.', 4),
    ('SAU-CAR-750', 6.50::numeric(10,2), 25.00::numeric(10,2), 6, 'Botanical Syrups Ltd.', 4),
    ('SAU-HAZ-750', 6.50::numeric(10,2), 20.00::numeric(10,2), 6, 'Botanical Syrups Ltd.', 4),
    ('SAU-CHO-2L', 33.00::numeric(10,2), 15.00::numeric(10,2), 6, 'Botanical Syrups Ltd.', 4),
    ('SAU-HNY-1L', 9.00::numeric(10,2), 20.00::numeric(10,2), 6, 'Meadow Apiaries', 4),
    ('SAU-OLI-1L', 48.00::numeric(10,2), 20.00::numeric(10,2), 6, 'Mediterranean Pantry', 5),
    ('SAU-TOM-2K', 20.00::numeric(10,2), 20.00::numeric(10,2), 6, 'Mediterranean Pantry', 5),
    ('SAU-BAL-500', 7.80::numeric(10,2), 15.00::numeric(10,2), 6, 'Mediterranean Pantry', 5),
    ('PKG-CUP8-50', 3.60::numeric(10,2), 40.00::numeric(10,2), 20, 'EcoPack Wholesale', 3),
    ('PKG-CUP12-50', 4.30::numeric(10,2), 40.00::numeric(10,2), 20, 'EcoPack Wholesale', 3),
    ('PKG-LID-50', 2.30::numeric(10,2), 40.00::numeric(10,2), 20, 'EcoPack Wholesale', 3),
    ('PKG-ICUP-50', 4.70::numeric(10,2), 35.00::numeric(10,2), 20, 'EcoPack Wholesale', 3),
    ('PKG-ILID-50', 2.50::numeric(10,2), 35.00::numeric(10,2), 20, 'EcoPack Wholesale', 3),
    ('PKG-NAP-50', 1.75::numeric(10,2), 35.00::numeric(10,2), 24, 'EcoPack Wholesale', 3),
    ('PKG-BAG-50', 5.00::numeric(10,2), 30.00::numeric(10,2), 10, 'EcoPack Wholesale', 3),
    ('PKG-BOX-50', 8.20::numeric(10,2), 25.00::numeric(10,2), 10, 'EcoPack Wholesale', 3)
) as v(sku, cost, min_stock, pack_size, supplier, supplier_days)
where p.sku = v.sku;

insert into public.events (name, starts_on, ends_on, sales_rise_from, sales_rise_to, multiplier, affected_skus)
select
  'Christmas',
  '2026-12-20'::date,
  '2026-12-26'::date,
  '2026-12-01'::date,
  '2026-12-26'::date,
  1.45,
  array['DRY-CRM-1L', 'DRY-BTR-250', 'DRG-CHOC-1K', 'COF-ARB-1K', 'SAU-CAR-750', 'PKG-CUP12-50']
where not exists (
  select 1 from public.events where name = 'Christmas'
);

insert into public.offers (sku, discount_pct, starts_at, ends_at, min_completed_orders, active)
select 'COF-ARB-1K', 15.00, now() - interval '1 day', now() + interval '14 days', 0, true
where not exists (
  select 1 from public.offers where sku = 'COF-ARB-1K' and discount_pct = 15.00 and active = true
);

insert into public.offers (sku, discount_pct, starts_at, ends_at, min_completed_orders, active)
select 'DRY-OAT-1L', 12.00, now() - interval '1 day', now() + interval '14 days', 2, true
where not exists (
  select 1 from public.offers where sku = 'DRY-OAT-1L' and discount_pct = 12.00 and active = true
);

insert into public.product_facts (sku, fact, value)
values
  ('DRY-OAT-1L', 'gluten_free', 'unknown'), ('DRY-OAT-1L', 'contains_nuts', 'no'), ('DRY-OAT-1L', 'halal', 'yes'),
  ('DRY-WHL-1L', 'gluten_free', 'yes'), ('DRY-WHL-1L', 'contains_nuts', 'no'), ('DRY-WHL-1L', 'halal', 'yes'),
  ('DRY-ALM-1L', 'gluten_free', 'yes'), ('DRY-ALM-1L', 'contains_nuts', 'yes'), ('DRY-ALM-1L', 'halal', 'yes'),
  ('DRY-SOY-1L', 'gluten_free', 'yes'), ('DRY-SOY-1L', 'contains_nuts', 'no'), ('DRY-SOY-1L', 'halal', 'yes'),
  ('DRY-CRM-1L', 'gluten_free', 'yes'), ('DRY-CRM-1L', 'contains_nuts', 'no'), ('DRY-CRM-1L', 'halal', 'yes'),
  ('DRY-BTR-250', 'gluten_free', 'yes'), ('DRY-BTR-250', 'contains_nuts', 'no'), ('DRY-BTR-250', 'halal', 'yes'),
  ('DRY-EGG-30', 'gluten_free', 'yes'), ('DRY-EGG-30', 'contains_nuts', 'no'), ('DRY-EGG-30', 'halal', 'yes'),
  ('DRY-YOG-1K', 'gluten_free', 'yes'), ('DRY-YOG-1K', 'contains_nuts', 'no'), ('DRY-YOG-1K', 'halal', 'yes'),
  ('COF-ARB-1K', 'gluten_free', 'yes'), ('COF-ARB-1K', 'contains_nuts', 'no'), ('COF-ARB-1K', 'halal', 'yes'),
  ('COF-ETH-1K', 'gluten_free', 'yes'), ('COF-ETH-1K', 'contains_nuts', 'no'), ('COF-ETH-1K', 'halal', 'yes'),
  ('COF-DCF-1K', 'gluten_free', 'yes'), ('COF-DCF-1K', 'contains_nuts', 'no'), ('COF-DCF-1K', 'halal', 'yes'),
  ('COF-MAT-1K', 'gluten_free', 'yes'), ('COF-MAT-1K', 'contains_nuts', 'no'), ('COF-MAT-1K', 'halal', 'yes'),
  ('COF-CHA-1K', 'gluten_free', 'yes'), ('COF-CHA-1K', 'contains_nuts', 'no'), ('COF-CHA-1K', 'halal', 'yes'),
  ('COF-EAR-1K', 'gluten_free', 'yes'), ('COF-EAR-1K', 'contains_nuts', 'no'), ('COF-EAR-1K', 'halal', 'yes'),
  ('COF-COC-1K', 'gluten_free', 'yes'), ('COF-COC-1K', 'contains_nuts', 'no'), ('COF-COC-1K', 'halal', 'yes'),
  ('COF-CLD-1L', 'gluten_free', 'yes'), ('COF-CLD-1L', 'contains_nuts', 'no'), ('COF-CLD-1L', 'halal', 'yes'),
  ('DRG-FLR-5K', 'gluten_free', 'no'), ('DRG-FLR-5K', 'contains_nuts', 'no'), ('DRG-FLR-5K', 'halal', 'yes'),
  ('DRG-SGR-5K', 'gluten_free', 'yes'), ('DRG-SGR-5K', 'contains_nuts', 'no'), ('DRG-SGR-5K', 'halal', 'yes'),
  ('DRG-BRS-5K', 'gluten_free', 'yes'), ('DRG-BRS-5K', 'contains_nuts', 'no'), ('DRG-BRS-5K', 'halal', 'yes'),
  ('DRG-OAT-5K', 'gluten_free', 'unknown'), ('DRG-OAT-5K', 'contains_nuts', 'no'), ('DRG-OAT-5K', 'halal', 'yes'),
  ('DRG-PAS-5K', 'gluten_free', 'no'), ('DRG-PAS-5K', 'contains_nuts', 'no'), ('DRG-PAS-5K', 'halal', 'yes'),
  ('DRG-RIC-5K', 'gluten_free', 'yes'), ('DRG-RIC-5K', 'contains_nuts', 'no'), ('DRG-RIC-5K', 'halal', 'yes'),
  ('DRG-ALM-1K', 'gluten_free', 'yes'), ('DRG-ALM-1K', 'contains_nuts', 'yes'), ('DRG-ALM-1K', 'halal', 'yes'),
  ('DRG-CHOC-1K', 'gluten_free', 'yes'), ('DRG-CHOC-1K', 'contains_nuts', 'unknown'), ('DRG-CHOC-1K', 'halal', 'yes'),
  ('SAU-VAN-750', 'gluten_free', 'yes'), ('SAU-VAN-750', 'contains_nuts', 'no'), ('SAU-VAN-750', 'halal', 'unknown'),
  ('SAU-CAR-750', 'gluten_free', 'yes'), ('SAU-CAR-750', 'contains_nuts', 'no'), ('SAU-CAR-750', 'halal', 'yes'),
  ('SAU-HAZ-750', 'gluten_free', 'yes'), ('SAU-HAZ-750', 'contains_nuts', 'yes'), ('SAU-HAZ-750', 'halal', 'yes'),
  ('SAU-CHO-2L', 'gluten_free', 'yes'), ('SAU-CHO-2L', 'contains_nuts', 'no'), ('SAU-CHO-2L', 'halal', 'yes'),
  ('SAU-HNY-1L', 'gluten_free', 'yes'), ('SAU-HNY-1L', 'contains_nuts', 'no'), ('SAU-HNY-1L', 'halal', 'yes'),
  ('SAU-OLI-1L', 'gluten_free', 'yes'), ('SAU-OLI-1L', 'contains_nuts', 'no'), ('SAU-OLI-1L', 'halal', 'yes'),
  ('SAU-TOM-2K', 'gluten_free', 'yes'), ('SAU-TOM-2K', 'contains_nuts', 'no'), ('SAU-TOM-2K', 'halal', 'yes'),
  ('SAU-BAL-500', 'gluten_free', 'yes'), ('SAU-BAL-500', 'contains_nuts', 'no'), ('SAU-BAL-500', 'halal', 'unknown')
on conflict (sku, fact)
do update set value = excluded.value;

insert into public.knowledge_entries (title, topic, answer, wordings, audience, source, status, check_again_on)
select v.title, v.topic, v.answer, v.wordings, v.audience, v.source, v.status, v.check_again_on
from (
  values
    ('Order cutoff time for next-day delivery', 'delivery', 'Orders confirmed before 4:00 PM Manila time (Monday to Saturday) qualify for next-day delivery. Orders confirmed after 4:00 PM are scheduled for the following delivery day.', 'cutoff cut-off time next day delivery schedule tomorrow dispatch deadline', 'buyers', 'ops_manual', 'approved', date '2027-12-31'),
    ('Minimum order value for free delivery', 'delivery', 'Standard delivery is free for orders of $150.00 or more within Metro Manila. Orders below $150.00 incur a flat $12.00 delivery fee.', 'minimum order free shipping delivery fee charge mov threshold', 'buyers', 'ops_manual', 'approved', date '2027-12-31'),
    ('Delivery schedule and operating days', 'delivery', 'We deliver Monday through Saturday between 7:00 AM and 5:00 PM. No regular deliveries are scheduled on Sundays or public holidays.', 'delivery hours days open weekend sunday holiday schedule window', 'buyers', 'ops_manual', 'approved', date '2027-12-31'),
    ('Same-day and rush delivery availability', 'delivery', 'Same-day rush delivery is available for in-stock items confirmed before 10:00 AM, subject to rider availability and a $20.00 express courier surcharge.', 'same day rush urgent express delivery emergency restock', 'buyers', 'ops_manual', 'approved', date '2027-12-31'),
    ('Warehouse pickup option', 'delivery', 'Buyers may pick up confirmed orders at our Paranaque distribution hub Monday to Saturday from 8:00 AM to 4:00 PM with at least 2 hours advance notice.', 'pickup pick up self collect warehouse hub address', 'buyers', 'warehouse_sop', 'approved', date '2027-12-31'),
    ('Accepted payment methods', 'billing', 'We accept bank transfers (BPI, BDO, UnionBank), corporate checks for approved credit accounts, GCash for balances under $500.00, and cash on delivery for Cafe tier accounts.', 'payment methods pay bank transfer cod cash on delivery gcash check', 'buyers', 'accounting_sop', 'approved', date '2027-12-31'),
    ('Credit terms and net payment eligibility', 'billing', 'Restaurant Group and Hotel Chain accounts may apply for Net 15 or Net 30 terms after 3 fulfilled cash-on-delivery orders and submission of business registration documents.', 'credit terms net 15 net 30 invoice terms deferred payment', 'buyers', 'accounting_sop', 'approved', date '2027-12-31'),
    ('Official receipts and VAT invoices', 'billing', 'A printed sales invoice accompanies every delivery, and a BIR-registered official receipt or VAT invoice is emailed within 24 hours of payment confirmation.', 'official receipt or vat invoice bir tax document', 'buyers', 'accounting_sop', 'approved', date '2027-12-31'),
    ('Tiered pricing and volume discounts', 'pricing', 'Pricing follows your account tier: Cafe accounts pay list price, Restaurant Group accounts receive 5% off list price, and Hotel Chain accounts receive 10% off list price.', 'discount tier pricing cafe restaurant hotel wholesale rate', 'buyers', 'sales_faq', 'approved', date '2027-12-31'),
    ('Order confirmation and modification window', 'orders', 'Draft orders remain open until confirmed or expired. Once confirmed, quantities or SKUs can only be modified within 30 minutes before warehouse picking begins.', 'edit change modify order after confirm update quantity', 'buyers', 'ops_manual', 'approved', date '2027-12-31'),
    ('Order cancellation policy', 'orders', 'Orders can be cancelled without penalty before dispatch. Cancellations requested after the delivery truck has departed incur a $15.00 restocking and return-trip fee.', 'cancel cancellation fee void order refund', 'buyers', 'ops_manual', 'approved', date '2027-12-31'),
    ('Expired draft order handling', 'orders', 'Unconfirmed draft orders automatically expire after 24 hours so reserved stock can be released. Simply send a new message or re-upload your list to generate a fresh draft.', 'expired draft order timeout reopen renew', 'buyers', 'ops_manual', 'approved', date '2027-12-31'),
    ('Large order review threshold', 'orders', 'Orders exceeding account threshold limits or showing price discrepancies are placed in needs_review status for quick manual verification by our account team.', 'needs review held order threshold approval verification', 'buyers', 'ops_manual', 'approved', date '2027-12-31'),
    ('Damaged or spoiled items on delivery', 'returns', 'Inspect chilled and dry goods upon arrival. Report any damaged, leaked, or spoiled items with a photo within 24 hours of delivery for a full credit memo or replacement.', 'damaged spoiled broken leaked expired item claim replacement credit', 'buyers', 'policy_doc', 'approved', date '2027-12-31'),
    ('Short-shipped or missing items', 'returns', 'If any SKU is missing from your delivery compared to the packing slip, notify us within 24 hours so we can dispatch the balance or issue an immediate invoice adjustment.', 'missing item short shipped incomplete delivery lacking', 'buyers', 'policy_doc', 'approved', date '2027-12-31'),
    ('Return and exchange policy for non-perishables', 'returns', 'Unopened, undamaged dry goods and packaging supplies may be returned or exchanged within 7 days of delivery with the original invoice.', 'return exchange dry goods packaging unopened', 'buyers', 'policy_doc', 'approved', date '2027-12-31'),
    ('Cold chain and refrigerated transport', 'food_safety', 'All dairy, cream, yogurt, and chilled products are transported in temperature-monitored insulated vans maintained between 2C and 4C from warehouse to kitchen.', 'cold chain refrigerated temperature dairy chilled transport', 'buyers', 'warehouse_sop', 'approved', date '2027-12-31'),
    ('Shelf life and best-before guarantee', 'food_safety', 'Chilled dairy items ship with at least 14 days remaining before best-before date, and dry goods, coffee, and syrups ship with at least 90 days remaining shelf life.', 'shelf life expiry expiration best before freshness', 'buyers', 'warehouse_sop', 'approved', date '2027-12-31'),
    ('Allergen and cross-contamination policy', 'food_safety', 'We track allergen attributes per SKU and mark unverified supplier claims as unknown. Buyers with strict allergen requirements should request the latest supplier specification sheet before ordering.', 'allergen allergy nuts gluten cross contamination', 'buyers', 'policy_doc', 'approved', date '2027-12-31'),
    ('Halal certification and documentation', 'food_safety', 'Digital copies of supplier Halal certificates for certified SKUs are available upon request through your account representative.', 'halal certificate certification muslim friendly documentation', 'buyers', 'policy_doc', 'approved', date '2027-12-31'),
    ('Product specification sheets and COA', 'food_safety', 'Certificates of Analysis and product specification sheets for coffee, dairy, and dry goods can be requested by SKU for hotel and restaurant QA audits.', 'spec sheet specification coa certificate of analysis qa audit', 'buyers', 'policy_doc', 'approved', date '2027-12-31'),
    ('Out-of-stock items and backorders', 'inventory', 'If a requested SKU is temporarily out of stock, we notify you before order confirmation with the next restock date or an equivalent substitute.', 'out of stock oos backorder unavailable restock substitute', 'buyers', 'ops_manual', 'approved', date '2027-12-31'),
    ('Sample requests for new accounts', 'sales', 'Qualified cafes, restaurants, and hotels may request a tasting sample kit of espresso beans, syrups, or plant-based milks through their assigned sales coordinator.', 'sample tasting trial kit demo new account', 'buyers', 'sales_faq', 'approved', date '2027-12-31'),
    ('Submitting orders via PDF, Excel, or photo', 'orders', 'You can place orders by typing items in chat, uploading a PDF purchase order, sending an Excel (.xlsx or .xls) sheet, or sending a clear photo of a handwritten prep list.', 'pdf excel xlsx xls photo handwritten purchase order po upload', 'buyers', 'sales_faq', 'approved', date '2027-12-31'),
    ('Staff escalation for unconfirmed product facts', 'food_safety', 'Never confirm a yes or no product fact for gluten_free, contains_nuts, or halal without checking the latest supplier spec sheet in the shared QA folder.', 'staff escalate product fact qa spec sheet confirm', 'staff', 'policy_doc', 'approved', date '2027-12-31')
) as v(title, topic, answer, wordings, audience, source, status, check_again_on)
where not exists (
  select 1 from public.knowledge_entries k where k.title = v.title and k.audience = v.audience
);

insert into public.customers (id, name, kind, tier_id, telegram_user_id)
values
  ('10000000-0000-4000-8000-000000000101'::uuid, 'Sunbeam Demo Cafe', 'cafe', 1, null),
  ('10000000-0000-4000-8000-000000000102'::uuid, 'Bayview Demo Hotel', 'hotel', 3, null)
on conflict (id) do nothing;

insert into public.learned_aliases (word, sku, customer_id, source)
values
  ('oatie milk', 'DRY-OAT-1L', '10000000-0000-4000-8000-000000000101'::uuid, 'buyer')
on conflict (lower(btrim(word)), customer_id) where customer_id is not null
do update set sku = excluded.sku, source = excluded.source;

create or replace function public.switch_demo_account(p_telegram_user_id bigint)
returns table (customer_id uuid, customer_name text, tier_id smallint)
language plpgsql
security invoker
set search_path = pg_catalog, public, pg_temp
as $$
declare
  v_account_1 constant uuid := '10000000-0000-4000-8000-000000000101'::uuid;
  v_account_2 constant uuid := '10000000-0000-4000-8000-000000000102'::uuid;
  v_current_id uuid;
  v_target_id uuid;
begin
  if p_telegram_user_id is null then
    raise exception using errcode = '22023', message = 'telegram_user_id is required';
  end if;

  select c.id into v_current_id
  from public.customers c
  where c.telegram_user_id = p_telegram_user_id;

  if v_current_id = v_account_1 then
    v_target_id := v_account_2;
  else
    v_target_id := v_account_1;
  end if;

  update public.customers
  set telegram_user_id = null
  where telegram_user_id = p_telegram_user_id;

  return query
  update public.customers c
  set telegram_user_id = p_telegram_user_id
  where c.id = v_target_id
  returning c.id, c.name, c.tier_id;
end;
$$;

revoke all on function public.switch_demo_account(bigint) from public, anon, authenticated;
grant execute on function public.switch_demo_account(bigint) to service_role;

commit;
