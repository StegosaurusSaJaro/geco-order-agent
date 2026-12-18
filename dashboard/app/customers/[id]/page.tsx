import Link from 'next/link';
import { notFound } from 'next/navigation';
import { AlertCircle } from 'lucide-react';
import { AppShell } from '@/components/AppShell';
import { Pagination } from '@/components/Pagination';
import { StatusBadge, TierBadge } from '@/components/StatusBadge';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Card, CardHeader, CardTitle } from '@/components/ui/card';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import { fetchCustomerProfile, isCustomerId, isPlaced, topProducts } from '@/lib/customers';
import { formatCurrency, formatDateTime, shortId, statusLabel } from '@/lib/format';
import { LIST_PAGE_SIZE } from '@/lib/list-page-size';
import { pageWindow, parsePage, slicePage } from '@/lib/pagination';
import { requireUser } from '@/lib/supabase';

export const dynamic = 'force-dynamic';

const HEAD_CLASS = 'px-4 text-xs font-medium text-muted-foreground';

export default async function CustomerProfilePage({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { id } = await params;
  if (!isCustomerId(id)) notFound();
  const { supabase, user } = await requireUser();
  const requestedPage = parsePage(await searchParams);
  const { customer, orders, lines, error } = await fetchCustomerProfile(supabase, id);
  const breadcrumb = [{ label: 'Customers', href: '/customers' }, { label: customer?.name ?? 'Customer' }];

  if (!customer && !error) notFound();

  const placed = orders.filter((order) => isPlaced(order.status));
  const currency = placed[0]?.currency ?? orders[0]?.currency ?? 'USD';
  const totalOrdered = Math.round(placed.reduce((sum, order) => sum + order.total, 0) * 100) / 100;
  const averageOrder = placed.length > 0 ? totalOrdered / placed.length : 0;
  const products = topProducts(orders, lines);
  const pages = pageWindow(requestedPage, orders.length, LIST_PAGE_SIZE);

  const stats = [
    ['Orders placed', String(placed.length)],
    ['Total ordered', formatCurrency(totalOrdered, currency)],
    ['Average order', formatCurrency(averageOrder, currency)],
    ['Last order', formatDateTime(placed[0]?.created_at)],
  ] as const;

  const details = customer
    ? ([
        ['Type', statusLabel(customer.kind)],
        ['Tier', <TierBadge key="tier" name={customer.tier_name} />],
        ['Contact', customer.contact_name || '—'],
        ['Phone', customer.phone || '—'],
        ['Delivery address', customer.delivery_address || '—'],
        ['Customer since', formatDateTime(customer.created_at)],
      ] as const)
    : [];

  return (
    <AppShell email={user.email} active="customers" breadcrumb={breadcrumb}>
      <div>
        <h1 className="text-[22px] font-semibold tracking-[-0.025em] leading-tight">
          {customer?.name ?? 'Customer'}
        </h1>
        <p className="mt-0.5 text-sm text-muted-foreground">
          Counts and totals include confirmed and fulfilled orders only.
        </p>
      </div>

      {error ? (
        <Alert variant="destructive">
          <AlertCircle className="size-4" />
          <AlertDescription>Failed to load customer: {error}</AlertDescription>
        </Alert>
      ) : null}

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {stats.map(([label, value]) => (
          <Card key={label} className="gap-1 px-4 py-3">
            <span className="text-xs text-muted-foreground">{label}</span>
            <span className="text-lg font-semibold tabular-nums">{value}</span>
          </Card>
        ))}
      </div>

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
        <Card className="py-0 gap-0 overflow-hidden">
          <CardHeader className="border-b border-border px-4 py-3">
            <CardTitle className="text-[13.5px] font-semibold">Details</CardTitle>
          </CardHeader>
          <dl className="divide-y divide-border text-sm">
            {details.map(([label, value]) => (
              <div key={label} className="flex justify-between gap-4 px-4 py-2.5">
                <dt className="text-muted-foreground shrink-0">{label}</dt>
                <dd className="text-right min-w-0 break-words">{value}</dd>
              </div>
            ))}
          </dl>
        </Card>

        <Card className="py-0 gap-0 overflow-hidden">
          <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border px-4 py-3">
            <CardTitle className="text-[13.5px] font-semibold">What They Order Most</CardTitle>
            <span className="text-xs text-muted-foreground">By quantity</span>
          </CardHeader>
          {products.length === 0 ? (
            <div className="px-4 py-10 text-center text-sm text-muted-foreground">
              No confirmed orders yet.
            </div>
          ) : (
            <Table>
              <TableHeader className="bg-sidebar">
                <TableRow className="hover:bg-transparent">
                  <TableHead className={HEAD_CLASS}>Product</TableHead>
                  <TableHead className={`${HEAD_CLASS} text-right`}>Quantity</TableHead>
                  <TableHead className={`${HEAD_CLASS} text-right`}>Orders</TableHead>
                  <TableHead className={`${HEAD_CLASS} text-right`}>Spent</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {products.map((product) => (
                  <TableRow key={`${product.sku}|${product.unit_code}`}>
                    <TableCell className="px-4 py-3">{product.name}</TableCell>
                    <TableCell className="px-4 py-3 text-right tabular-nums">
                      {product.quantity} {product.unit_code}
                    </TableCell>
                    <TableCell className="px-4 py-3 text-right tabular-nums">
                      {product.order_count}
                    </TableCell>
                    <TableCell className="px-4 py-3 text-right tabular-nums">
                      {formatCurrency(product.sales, currency)}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </Card>
      </div>

      <Card className="py-0 gap-0 overflow-hidden">
        <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border px-4 py-3">
          <CardTitle className="text-[13.5px] font-semibold">Order List</CardTitle>
          <span className="text-xs text-muted-foreground tabular-nums">
            {orders.length} {orders.length === 1 ? 'order' : 'orders'} · {placed.length} placed
          </span>
        </CardHeader>
        {orders.length === 0 ? (
          <div className="px-4 py-10 text-center text-sm text-muted-foreground">No orders yet.</div>
        ) : (
          <Table>
            <TableHeader className="bg-sidebar">
              <TableRow className="hover:bg-transparent">
                <TableHead className={HEAD_CLASS}>Order</TableHead>
                <TableHead className={HEAD_CLASS}>Status</TableHead>
                <TableHead className={`${HEAD_CLASS} text-right`}>Total</TableHead>
                <TableHead className={`${HEAD_CLASS} text-right`}>Time</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {slicePage(orders, pages).map((order) => (
                <TableRow key={order.id} className="hover:bg-sidebar/70">
                  <TableCell className="px-4 py-3">
                    <Link
                      href={`/orders/${order.id}`}
                      className="font-medium text-foreground hover:text-[var(--brand-crimson)] hover:underline underline-offset-4"
                    >
                      <span className="font-mono tabular-nums">#{shortId(order.id)}</span>
                      {order.po_number ? (
                        <span className="font-mono tabular-nums text-muted-foreground">
                          {' · '}
                          {order.po_number}
                        </span>
                      ) : null}
                    </Link>
                  </TableCell>
                  <TableCell className="px-4 py-3">
                    <StatusBadge status={order.status} />
                  </TableCell>
                  <TableCell className="px-4 py-3 text-right tabular-nums">
                    {formatCurrency(order.total, order.currency)}
                  </TableCell>
                  <TableCell className="px-4 py-3 text-right text-muted-foreground tabular-nums">
                    {formatDateTime(order.created_at)}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
        <Pagination pages={pages} basePath={`/customers/${id}`} itemLabel="orders" />
      </Card>
    </AppShell>
  );
}
