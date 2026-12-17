import type { PostgrestError } from '@supabase/supabase-js';
import Link from 'next/link';
import { AlertCircle } from 'lucide-react';
import { AppShell } from '@/components/AppShell';
import { Pagination } from '@/components/Pagination';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Card, CardHeader, CardTitle } from '@/components/ui/card';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { formatDateTime, one, shortId } from '@/lib/format';
import { pageWindow, parsePage, slicePage } from '@/lib/pagination';
import { requireUser } from '@/lib/supabase';
import { cn } from '@/lib/utils';

export const dynamic = 'force-dynamic';

const FOLLOW_UPS_PAGE_SIZE = 10;
const THIRTY_DAYS_MS = 30 * 24 * 60 * 60 * 1000;
const SEVEN_DAYS_MS = 7 * 24 * 60 * 60 * 1000;
const CONFIRMED_ORDER_STATUSES = new Set(['confirmed', 'fulfilled']);

type FollowUpFilter = 'all' | 'reminders' | 'offers' | 'stopped';
type FollowUpCustomer = { id: string; name: string; follow_ups_stopped_at: string | null };
type FollowUpOffer = { id: number; discount_pct: number | string; products: { name: string } | { name: string }[] | null };
type FollowUpRow = {
  id: number;
  customer_id: string;
  order_id: string | null;
  offer_id: number | null;
  kind: 'reminder' | 'offer' | string;
  sent_at: string;
  customers: FollowUpCustomer | FollowUpCustomer[] | null;
  offers: FollowUpOffer | FollowUpOffer[] | null;
};
type ConfirmedOrderRow = {
  id: string;
  customer_id: string;
  status: string;
  version: number;
  confirmed_at: string | null;
  created_at: string;
};
type OrderLineOfferRow = { order_id: string; version: number; offer_id: number | null };
type FollowUpResult =
  | { label: 'Ordered with the Offer'; orderId: string; tone: 'offer' }
  | { label: 'Ordered afterwards'; orderId: string; tone: 'afterwards' }
  | { label: 'Stopped messages'; orderId: null; tone: 'stopped' }
  | { label: 'No order yet'; orderId: null; tone: 'none' };

const FILTER_OPTIONS: readonly { key: FollowUpFilter; label: string }[] = [
  { key: 'all', label: 'All' },
  { key: 'reminders', label: 'Reminders' },
  { key: 'offers', label: 'Offers' },
  { key: 'stopped', label: 'Stopped messages' },
];

const RESULT_DOT_CLASSES: Record<FollowUpResult['tone'], string> = {
  offer: 'bg-[var(--dot-green)]',
  afterwards: 'bg-[var(--dot-amber)]',
  stopped: 'bg-[var(--dot-red)]',
  none: 'bg-[var(--dot-zinc)]',
};

function parseFollowUpFilter(source: Record<string, string | string[] | undefined>): FollowUpFilter {
  const raw = source.filter;
  const value = Array.isArray(raw) ? raw[0] : raw;
  return value === 'reminders' || value === 'offers' || value === 'stopped' ? value : 'all';
}

function filterFollowUps(rows: FollowUpRow[], filter: FollowUpFilter): FollowUpRow[] {
  if (filter === 'reminders') return rows.filter((row) => row.kind === 'reminder');
  if (filter === 'offers') return rows.filter((row) => row.kind === 'offer');
  if (filter === 'stopped') return rows.filter((row) => one(row.customers)?.follow_ups_stopped_at != null);
  return rows;
}

function formatFollowUpOffer(followUp: FollowUpRow): string {
  if (followUp.kind !== 'offer') return '—';
  const offer = one(followUp.offers);
  if (!offer) return '—';
  return `${one(offer.products)?.name ?? 'Unknown product'} (${Number(offer.discount_pct)}%)`;
}

function classifyFollowUpResult(
  followUp: FollowUpRow,
  ordersByCustomer: Map<string, ConfirmedOrderRow[]>,
  offersByOrderVersion: Map<string, Set<number>>
): FollowUpResult {
  const sentMs = new Date(followUp.sent_at).getTime();
  const customerOrders = (ordersByCustomer.get(followUp.customer_id) ?? []).filter((order) => {
    const orderMs = new Date(order.confirmed_at ?? order.created_at).getTime();
    return Number.isFinite(sentMs) && Number.isFinite(orderMs) && orderMs >= sentMs;
  });

  if (followUp.offer_id !== null) {
    const offerOrder = customerOrders.find((order) =>
      offersByOrderVersion.get(`${order.id}:${order.version}`)?.has(followUp.offer_id as number)
    );
    if (offerOrder) return { label: 'Ordered with the Offer', orderId: offerOrder.id, tone: 'offer' };
  }

  const subsequentOrder = customerOrders.find(
    (order) => new Date(order.confirmed_at ?? order.created_at).getTime() - sentMs <= SEVEN_DAYS_MS
  );
  if (subsequentOrder) return { label: 'Ordered afterwards', orderId: subsequentOrder.id, tone: 'afterwards' };

  if (one(followUp.customers)?.follow_ups_stopped_at != null) {
    return { label: 'Stopped messages', orderId: null, tone: 'stopped' };
  }
  return { label: 'No order yet', orderId: null, tone: 'none' };
}

export default async function FollowUpsPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { supabase, user } = await requireUser();
  const params = await searchParams;
  const activeFilter = parseFollowUpFilter(params);
  const requestedPage = parsePage(params);
  const nowMs = Date.now();
  const thirtyDaysAgoMs = nowMs - THIRTY_DAYS_MS;

  const [followUpsRes, stoppedCustomersRes] = await Promise.all([
    supabase
      .from('follow_ups')
      .select('id, customer_id, order_id, offer_id, kind, sent_at, customers(id, name, follow_ups_stopped_at), offers(id, discount_pct, products(name))')
      .not('sent_at', 'is', null)
      .order('sent_at', { ascending: false })
      .order('id', { ascending: false }),
    supabase
      .from('customers')
      .select('id', { count: 'exact', head: true })
      .gte('follow_ups_stopped_at', new Date(thirtyDaysAgoMs).toISOString()),
  ]);

  const followUps = (followUpsRes.data ?? []) as unknown as FollowUpRow[];
  const customerIds = Array.from(new Set(followUps.map((row) => row.customer_id)));

  let orders: ConfirmedOrderRow[] = [];
  let ordersError: PostgrestError | null = null;
  if (customerIds.length > 0) {
    const res = await supabase
      .from('orders')
      .select('id, customer_id, status, version, confirmed_at, created_at')
      .in('customer_id', customerIds)
      .in('status', ['confirmed', 'fulfilled'])
      .order('confirmed_at', { ascending: false })
      .order('created_at', { ascending: false });
    orders = (res.data ?? []) as ConfirmedOrderRow[];
    ordersError = res.error;
  }

  const orderIds = orders.map((order) => order.id);
  let orderLines: OrderLineOfferRow[] = [];
  let orderLinesError: PostgrestError | null = null;
  if (orderIds.length > 0) {
    const res = await supabase
      .from('order_lines')
      .select('order_id, version, offer_id')
      .in('order_id', orderIds);
    orderLines = (res.data ?? []) as OrderLineOfferRow[];
    orderLinesError = res.error;
  }

  const queryError = followUpsRes.error ?? stoppedCustomersRes.error ?? ordersError ?? orderLinesError ?? null;

  const ordersByCustomer = new Map<string, ConfirmedOrderRow[]>();
  for (const order of orders) {
    if (!CONFIRMED_ORDER_STATUSES.has(order.status)) continue;
    const list = ordersByCustomer.get(order.customer_id);
    if (list) list.push(order);
    else ordersByCustomer.set(order.customer_id, [order]);
  }

  const offersByOrderVersion = new Map<string, Set<number>>();
  for (const line of orderLines) {
    if (line.offer_id === null) continue;
    const key = `${line.order_id}:${line.version}`;
    let set = offersByOrderVersion.get(key);
    if (!set) {
      set = new Set<number>();
      offersByOrderVersion.set(key, set);
    }
    set.add(line.offer_id);
  }

  const recentFollowUps = followUps.filter((row) => {
    const sentMs = new Date(row.sent_at).getTime();
    return !Number.isNaN(sentMs) && sentMs >= thirtyDaysAgoMs;
  });
  const orderedCustomerIds = new Set<string>();
  for (const followUp of recentFollowUps) {
    if (orderedCustomerIds.has(followUp.customer_id)) continue;
    const res = classifyFollowUpResult(followUp, ordersByCustomer, offersByOrderVersion);
    if (res.tone === 'offer' || res.tone === 'afterwards') {
      orderedCustomerIds.add(followUp.customer_id);
    }
  }

  const filteredRows = filterFollowUps(followUps, activeFilter);
  const pages = pageWindow(requestedPage, filteredRows.length, FOLLOW_UPS_PAGE_SIZE);
  const pageRows = slicePage(filteredRows, pages);
  const paginationParams: Record<string, string> = activeFilter === 'all' ? {} : { filter: activeFilter };

  const metrics = [
    { label: 'Follow-ups sent', value: recentFollowUps.length },
    { label: 'Buyers who ordered afterwards', value: orderedCustomerIds.size },
    { label: 'Buyers who stopped messages', value: stoppedCustomersRes.count ?? 0 },
  ];

  return (
    <AppShell email={user.email} active="follow-ups" breadcrumb={[{ label: 'Follow-ups' }]}>
      <div>
        <h1 className="text-[22px] font-semibold tracking-[-0.025em] leading-tight">Follow-ups</h1>
        <p className="mt-0.5 text-sm text-muted-foreground">Reminders and Offers sent to Buyers.</p>
      </div>

      {queryError ? (
        <Alert variant="destructive">
          <AlertCircle className="size-4" />
          <AlertDescription>Failed to load follow-ups: {queryError.message}</AlertDescription>
        </Alert>
      ) : null}

      <section aria-label="Follow-up metrics" className="border-y border-border/80">
        <div className="grid grid-cols-1 sm:grid-cols-3 divide-y sm:divide-y-0 sm:divide-x divide-border/70">
          {metrics.map((metric) => (
            <div key={metric.label} className="flex flex-col gap-1.5 px-4 py-3.5 sm:px-5 text-left">
              <div className="text-[12.5px] font-medium text-muted-foreground">{metric.label}</div>
              <div className="text-[28px] font-semibold tracking-[-0.03em] leading-none tabular-nums text-foreground">
                {metric.value}
              </div>
              <div className="text-xs text-muted-foreground tabular-nums">Last 30 days</div>
            </div>
          ))}
        </div>
      </section>

      <div className="flex flex-wrap items-center gap-1.5" role="navigation" aria-label="Filter follow-ups">
        {FILTER_OPTIONS.map((option) => {
          const isActive = activeFilter === option.key;
          return (
            <Link
              key={option.key}
              href={option.key === 'all' ? '/follow-ups' : `/follow-ups?filter=${option.key}`}
              aria-current={isActive ? 'page' : undefined}
              className={cn(
                'rounded-md border px-2.5 py-1 text-xs font-medium transition-colors',
                isActive
                  ? 'border-foreground bg-foreground text-background'
                  : 'border-border bg-background text-muted-foreground hover:bg-sidebar hover:text-foreground'
              )}
            >
              {option.label}
            </Link>
          );
        })}
      </div>

      <Card className="py-0 gap-0 overflow-hidden">
        <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border px-4 py-3">
          <CardTitle className="text-[13.5px] font-semibold">Sent Follow-ups</CardTitle>
          <span className="text-xs text-muted-foreground tabular-nums">
            {filteredRows.length} {filteredRows.length === 1 ? 'message' : 'messages'}
          </span>
        </CardHeader>

        {filteredRows.length === 0 ? (
          <div className="px-4 py-10 text-center text-sm text-muted-foreground">
            No follow-up messages match this filter.
          </div>
        ) : (
          <>
            <Table>
              <TableHeader className="bg-sidebar">
                <TableRow className="hover:bg-transparent">
                  <TableHead className="px-4 text-xs font-medium text-muted-foreground">Buyer</TableHead>
                  <TableHead className="hidden px-4 text-xs font-medium text-muted-foreground sm:table-cell">Type</TableHead>
                  <TableHead className="hidden px-4 text-xs font-medium text-muted-foreground sm:table-cell">Offer</TableHead>
                  <TableHead className="hidden px-4 text-xs font-medium text-muted-foreground sm:table-cell">Sent</TableHead>
                  <TableHead className="px-4 text-xs font-medium text-muted-foreground">Result</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {pageRows.map((row) => {
                  const buyerName = one(row.customers)?.name ?? 'Unknown buyer';
                  const typeLabel = row.kind === 'reminder' ? 'Reminder' : row.kind === 'offer' ? 'Offer' : row.kind;
                  const offerLabel = formatFollowUpOffer(row);
                  const sentLabel = formatDateTime(row.sent_at);
                  const result = classifyFollowUpResult(row, ordersByCustomer, offersByOrderVersion);

                  return (
                    <TableRow key={row.id} className="hover:bg-sidebar/70">
                      <TableCell className="px-4 py-3 whitespace-normal">
                        <span className="font-medium text-foreground">{buyerName}</span>
                        <span className="mt-0.5 block text-xs text-muted-foreground sm:hidden">
                          {typeLabel}
                          {offerLabel !== '—' ? ` · ${offerLabel}` : ''}
                          {` · ${sentLabel}`}
                        </span>
                      </TableCell>
                      <TableCell className="hidden px-4 py-3 text-muted-foreground sm:table-cell">{typeLabel}</TableCell>
                      <TableCell className="hidden px-4 py-3 text-muted-foreground sm:table-cell">{offerLabel}</TableCell>
                      <TableCell className="hidden px-4 py-3 text-muted-foreground tabular-nums sm:table-cell">{sentLabel}</TableCell>
                      <TableCell className="px-4 py-3 whitespace-normal">
                        <div className="flex flex-wrap items-center gap-2">
                          <Badge variant="outline" className="gap-1.5 font-medium">
                            <span aria-hidden="true" className={cn('size-1.5 rounded-full shrink-0', RESULT_DOT_CLASSES[result.tone])} />
                            {result.label}
                          </Badge>
                          {result.orderId ? (
                            <Link
                              href={`/orders/${result.orderId}`}
                              className="font-mono text-xs font-medium text-foreground tabular-nums hover:text-[var(--brand-crimson)] hover:underline underline-offset-4"
                            >
                              #{shortId(result.orderId)}
                            </Link>
                          ) : null}
                        </div>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>

            <Pagination pages={pages} basePath="/follow-ups" params={paginationParams} itemLabel="follow-ups" />
          </>
        )}
      </Card>
    </AppShell>
  );
}
