import Link from 'next/link';
import { AlertCircle } from 'lucide-react';
import { AppShell } from '@/components/AppShell';
import { Pagination } from '@/components/Pagination';
import { TierBadge } from '@/components/StatusBadge';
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
import { fetchCustomerSummaries } from '@/lib/customers';
import { formatCurrency, formatDateTime, statusLabel } from '@/lib/format';
import { LIST_PAGE_SIZE } from '@/lib/list-page-size';
import { pageWindow, parsePage, slicePage } from '@/lib/pagination';
import { requireUser } from '@/lib/supabase';

export const dynamic = 'force-dynamic';

const HEAD_CLASS = 'px-4 text-xs font-medium text-muted-foreground';

export default async function CustomersPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { supabase, user } = await requireUser();
  const requestedPage = parsePage(await searchParams);
  const { customers, error } = await fetchCustomerSummaries(supabase);
  const pages = pageWindow(requestedPage, customers.length, LIST_PAGE_SIZE);
  const ordering = customers.filter((customer) => customer.placed_count > 0).length;

  return (
    <AppShell email={user.email} active="customers" breadcrumb={[{ label: 'Customers' }]}>
      <div>
        <h1 className="text-[22px] font-semibold tracking-[-0.025em] leading-tight">Customers</h1>
        <p className="mt-0.5 text-sm text-muted-foreground tabular-nums">
          {customers.length} {customers.length === 1 ? 'business' : 'businesses'} · {ordering} with
          confirmed orders
        </p>
      </div>

      {error ? (
        <Alert variant="destructive">
          <AlertCircle className="size-4" />
          <AlertDescription>Failed to load customers: {error}</AlertDescription>
        </Alert>
      ) : null}

      <Card className="py-0 gap-0 overflow-hidden">
        <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border px-4 py-3">
          <CardTitle className="text-[13.5px] font-semibold">All Customers</CardTitle>
          <span className="text-xs text-muted-foreground">Most orders first</span>
        </CardHeader>
        {customers.length === 0 ? (
          <div className="px-4 py-10 text-center text-sm text-muted-foreground">
            No customers yet. Approved sign-ups appear here.
          </div>
        ) : (
          <Table>
            <TableHeader className="bg-sidebar">
              <TableRow className="hover:bg-transparent">
                <TableHead className={HEAD_CLASS}>Business</TableHead>
                <TableHead className={HEAD_CLASS}>Type</TableHead>
                <TableHead className={HEAD_CLASS}>Tier</TableHead>
                <TableHead className={`${HEAD_CLASS} text-right`}>Orders</TableHead>
                <TableHead className={`${HEAD_CLASS} text-right`}>Total ordered</TableHead>
                <TableHead className={`${HEAD_CLASS} text-right`}>Last order</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {slicePage(customers, pages).map((customer) => (
                <TableRow key={customer.id} className="hover:bg-sidebar/70">
                  <TableCell className="px-4 py-3">
                    <Link
                      href={`/customers/${customer.id}`}
                      className="font-medium text-foreground hover:text-[var(--brand-crimson)] hover:underline underline-offset-4"
                    >
                      {customer.name}
                    </Link>
                  </TableCell>
                  <TableCell className="px-4 py-3">{statusLabel(customer.kind)}</TableCell>
                  <TableCell className="px-4 py-3">
                    <TierBadge name={customer.tier_name} />
                  </TableCell>
                  <TableCell className="px-4 py-3 text-right tabular-nums">
                    {customer.placed_count}
                  </TableCell>
                  <TableCell className="px-4 py-3 text-right tabular-nums">
                    {formatCurrency(customer.total_spent, customer.currency)}
                  </TableCell>
                  <TableCell className="px-4 py-3 text-right text-muted-foreground tabular-nums">
                    {formatDateTime(customer.last_order_at)}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
        <Pagination pages={pages} basePath="/customers" itemLabel="customers" />
      </Card>
    </AppShell>
  );
}
