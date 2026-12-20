import type { SupabaseClient } from '@supabase/supabase-js';
import { one } from '@/lib/format';

export const PLACED_STATUSES = ['confirmed', 'fulfilled'] as const;
export const TOP_PRODUCTS_LIMIT = 8;

const FETCH_PAGE_SIZE = 500;
const ORDER_ID_CHUNK = 100;
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const PLACED_SET = new Set<string>(PLACED_STATUSES);

type TierJoin = { name: string } | { name: string }[] | null;

type RawCustomerRow = {
  id: string;
  name: string;
  kind: string;
  created_at: string;
  tiers: TierJoin;
};

type RawProfileCustomerRow = RawCustomerRow & {
  contact_name: string | null;
  phone: string | null;
  delivery_address: string | null;
};

export type CustomerOrderStat = {
  customer_id: string;
  status: string;
  total: number | string;
  currency: string;
  created_at: string;
};

export type CustomerSummary = {
  id: string;
  name: string;
  kind: string;
  tier_name: string;
  created_at: string;
  placed_count: number;
  total_spent: number;
  currency: string;
  last_order_at: string | null;
};

export type CustomerOrder = {
  id: string;
  status: string;
  po_number: string | null;
  version: number;
  currency: string;
  total: number;
  created_at: string;
};

export type CustomerOrderLine = {
  order_id: string;
  version: number;
  sku: string;
  product_name: string;
  quantity: number;
  unit_code: string;
  line_total: number;
};

export type TopProduct = {
  sku: string;
  name: string;
  unit_code: string;
  quantity: number;
  sales: number;
  order_count: number;
};

export type CustomerProfile = {
  id: string;
  name: string;
  kind: string;
  tier_name: string;
  created_at: string;
  contact_name: string | null;
  phone: string | null;
  delivery_address: string | null;
};

type RawLineRow = {
  order_id: string;
  version: number;
  sku: string;
  quantity: number | string;
  unit_code: string;
  line_total: number | string;
  products: { name: string } | { name: string }[] | null;
};

function toNumber(value: number | string | null | undefined): number {
  const numeric = Number(value ?? 0);
  return Number.isFinite(numeric) ? numeric : 0;
}

function roundMoney(value: number): number {
  return Math.round(value * 100) / 100;
}

export function isPlaced(status: string): boolean {
  return PLACED_SET.has(status);
}

export function isCustomerId(value: string): boolean {
  return UUID_RE.test(value);
}

export function summarizeCustomers(
  customers: { id: string; name: string; kind: string; tier_name: string; created_at: string }[],
  orders: CustomerOrderStat[]
): CustomerSummary[] {
  const byCustomer = new Map<string, { count: number; spent: number; currency: string; last: string | null }>();
  for (const order of orders) {
    if (!isPlaced(order.status)) continue;
    const entry = byCustomer.get(order.customer_id) ?? {
      count: 0,
      spent: 0,
      currency: order.currency,
      last: null,
    };
    entry.count += 1;
    entry.spent = roundMoney(entry.spent + toNumber(order.total));
    if (!entry.last || Date.parse(order.created_at) > Date.parse(entry.last)) {
      entry.last = order.created_at;
    }
    byCustomer.set(order.customer_id, entry);
  }

  return customers
    .map((customer) => {
      const stats = byCustomer.get(customer.id);
      return {
        ...customer,
        placed_count: stats?.count ?? 0,
        total_spent: stats?.spent ?? 0,
        currency: stats?.currency ?? 'USD',
        last_order_at: stats?.last ?? null,
      };
    })
    .sort(
      (a, b) =>
        b.placed_count - a.placed_count ||
        b.total_spent - a.total_spent ||
        a.name.localeCompare(b.name)
    );
}

export function topProducts(
  orders: CustomerOrder[],
  lines: CustomerOrderLine[],
  limit = TOP_PRODUCTS_LIMIT
): TopProduct[] {
  const placedVersion = new Map<string, number>();
  for (const order of orders) {
    if (isPlaced(order.status)) placedVersion.set(order.id, order.version);
  }

  const bySku = new Map<string, TopProduct>();
  const ordersBySku = new Map<string, Set<string>>();
  for (const line of lines) {
    if (placedVersion.get(line.order_id) !== line.version) continue;
    const key = `${line.sku}|${line.unit_code}`;
    const entry = bySku.get(key) ?? {
      sku: line.sku,
      name: line.product_name,
      unit_code: line.unit_code,
      quantity: 0,
      sales: 0,
      order_count: 0,
    };
    const orderIds = ordersBySku.get(key) ?? new Set<string>();
    orderIds.add(line.order_id);
    ordersBySku.set(key, orderIds);
    entry.quantity = roundMoney(entry.quantity + line.quantity);
    entry.sales = roundMoney(entry.sales + line.line_total);
    entry.order_count = orderIds.size;
    bySku.set(key, entry);
  }

  return Array.from(bySku.values())
    .sort((a, b) => b.quantity - a.quantity || b.sales - a.sales || a.sku.localeCompare(b.sku))
    .slice(0, limit);
}

export async function fetchCustomerSummaries(
  supabase: SupabaseClient
): Promise<{ customers: CustomerSummary[]; error: string | null }> {
  const rawCustomers: RawCustomerRow[] = [];
  for (let offset = 0; ; offset += FETCH_PAGE_SIZE) {
    const customersRes = await supabase
      .from('customers')
      .select('id, name, kind, created_at, tiers(name)')
      .order('name', { ascending: true })
      .order('id', { ascending: true })
      .range(offset, offset + FETCH_PAGE_SIZE - 1);
    if (customersRes.error) {
      return { customers: [], error: customersRes.error.message };
    }
    const page = (customersRes.data ?? []) as unknown as RawCustomerRow[];
    rawCustomers.push(...page);
    if (page.length < FETCH_PAGE_SIZE) break;
  }

  const orders: CustomerOrderStat[] = [];
  for (let offset = 0; ; offset += FETCH_PAGE_SIZE) {
    const ordersRes = await supabase
      .from('orders')
      .select('customer_id, status, total, currency, created_at')
      .in('status', [...PLACED_STATUSES])
      .order('id', { ascending: true })
      .range(offset, offset + FETCH_PAGE_SIZE - 1);
    if (ordersRes.error) {
      return { customers: [], error: ordersRes.error.message };
    }
    const page = (ordersRes.data ?? []) as CustomerOrderStat[];
    orders.push(...page);
    if (page.length < FETCH_PAGE_SIZE) break;
  }

  const customers = rawCustomers.map((row) => ({
    id: row.id,
    name: row.name,
    kind: row.kind,
    tier_name: one(row.tiers)?.name ?? '—',
    created_at: row.created_at,
  }));

  return { customers: summarizeCustomers(customers, orders), error: null };
}

export async function fetchCustomerProfile(
  supabase: SupabaseClient,
  id: string
): Promise<{
  customer: CustomerProfile | null;
  orders: CustomerOrder[];
  lines: CustomerOrderLine[];
  error: string | null;
}> {
  const customerRes = await supabase
    .from('customers')
    .select('id, name, kind, created_at, contact_name, phone, delivery_address, tiers(name)')
    .eq('id', id)
    .maybeSingle();
  if (customerRes.error) {
    return { customer: null, orders: [], lines: [], error: customerRes.error.message };
  }
  if (!customerRes.data) {
    return { customer: null, orders: [], lines: [], error: null };
  }

  const row = customerRes.data as unknown as RawProfileCustomerRow;
  const customer: CustomerProfile = {
    id: row.id,
    name: row.name,
    kind: row.kind,
    tier_name: one(row.tiers)?.name ?? '—',
    created_at: row.created_at,
    contact_name: row.contact_name,
    phone: row.phone,
    delivery_address: row.delivery_address,
  };

  const orders: CustomerOrder[] = [];
  for (let offset = 0; ; offset += FETCH_PAGE_SIZE) {
    const ordersRes = await supabase
      .from('orders')
      .select('id, status, po_number, version, currency, total, created_at')
      .eq('customer_id', id)
      .order('created_at', { ascending: false })
      .order('id', { ascending: false })
      .range(offset, offset + FETCH_PAGE_SIZE - 1);
    if (ordersRes.error) {
      return { customer, orders: [], lines: [], error: ordersRes.error.message };
    }
    const page = (ordersRes.data ?? []) as (Omit<CustomerOrder, 'total'> & { total: number | string })[];
    orders.push(...page.map((order) => ({ ...order, total: toNumber(order.total) })));
    if (page.length < FETCH_PAGE_SIZE) break;
  }

  const placedIds = orders.filter((order) => isPlaced(order.status)).map((order) => order.id);
  const lines: CustomerOrderLine[] = [];
  for (let i = 0; i < placedIds.length; i += ORDER_ID_CHUNK) {
    const chunk = placedIds.slice(i, i + ORDER_ID_CHUNK);
    for (let offset = 0; ; offset += FETCH_PAGE_SIZE) {
      const linesRes = await supabase
        .from('order_lines')
        .select('order_id, version, sku, quantity, unit_code, line_total, products(name)')
        .in('order_id', chunk)
        .order('order_id', { ascending: true })
        .order('version', { ascending: true })
        .order('line_no', { ascending: true })
        .range(offset, offset + FETCH_PAGE_SIZE - 1);
      if (linesRes.error) {
        return { customer, orders, lines: [], error: linesRes.error.message };
      }
      const page = (linesRes.data ?? []) as unknown as RawLineRow[];
      lines.push(
        ...page.map((line) => ({
          order_id: line.order_id,
          version: line.version,
          sku: line.sku,
          product_name: one(line.products)?.name ?? line.sku,
          quantity: toNumber(line.quantity),
          unit_code: line.unit_code,
          line_total: toNumber(line.line_total),
        }))
      );
      if (page.length < FETCH_PAGE_SIZE) break;
    }
  }

  return { customer, orders, lines, error: null };
}
