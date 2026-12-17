import { AlertCircle } from 'lucide-react';
import { AppShell } from '@/components/AppShell';
import { LiveRefresh } from '@/components/LiveRefresh';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Card, CardHeader, CardTitle } from '@/components/ui/card';
import { Pagination } from '@/components/Pagination';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import { one } from '@/lib/format';
import { LIST_PAGE_SIZE } from '@/lib/list-page-size';
import { pageWindow, parsePage, slicePage } from '@/lib/pagination';
import { getSupabaseConfig, requireUser } from '@/lib/supabase';
import { cn } from '@/lib/utils';
import { OfferForm } from './OfferForm';

export const dynamic = 'force-dynamic';

const OFFER_DATE_FORMAT = new Intl.DateTimeFormat('en-US', {
  month: 'short',
  day: 'numeric',
  year: 'numeric',
  timeZone: 'Asia/Manila',
});

type ProductRow = {
  sku: string;
  name: string;
  cost: number | string | null;
};

type TierRow = {
  id: number;
  name: string;
};

type TierPriceRow = {
  tier_id: number;
  sku: string;
  unit_price: number | string;
};

type OfferRow = {
  id: number;
  discount_pct: number | string;
  starts_at: string;
  ends_at: string;
  products: { name: string } | { name: string }[] | null;
};

function formatOfferDates(offer: OfferRow): string {
  const start = OFFER_DATE_FORMAT.format(new Date(offer.starts_at));
  const end = OFFER_DATE_FORMAT.format(new Date(offer.ends_at));
  return `${start} to ${end}`;
}

export default async function OffersPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { supabase, user } = await requireUser();
  const requestedPage = parsePage(await searchParams);
  const now = new Date();

  const [productsRes, tiersRes, pricesRes, offersRes] = await Promise.all([
    supabase
      .from('products')
      .select('sku, name, cost')
      .eq('active', true)
      .order('name', { ascending: true }),
    supabase.from('tiers').select('id, name').order('id', { ascending: true }),
    supabase.from('tier_prices').select('tier_id, sku, unit_price'),
    supabase
      .from('offers')
      .select('id, discount_pct, starts_at, ends_at, products(name)')
      .eq('active', true)
      .gt('ends_at', now.toISOString())
      .order('starts_at', { ascending: true })
      .order('id', { ascending: true }),
  ]);

  const queryError =
    productsRes.error ?? tiersRes.error ?? pricesRes.error ?? offersRes.error;
  const products = ((productsRes.data ?? []) as ProductRow[]).map((row) => ({
    sku: row.sku,
    name: row.name,
    cost: row.cost === null ? null : Number(row.cost),
  }));
  const tiers = (tiersRes.data ?? []) as TierRow[];
  const prices = ((pricesRes.data ?? []) as TierPriceRow[]).map((row) => ({
    tierId: row.tier_id,
    sku: row.sku,
    unitPrice: Number(row.unit_price),
  }));
  const offers = (offersRes.data ?? []) as unknown as OfferRow[];
  const pages = pageWindow(requestedPage, offers.length, LIST_PAGE_SIZE);

  return (
    <>
      <LiveRefresh
        {...getSupabaseConfig()}
        channelName="offers"
        subscriptions={[{ table: 'offers', event: '*' }]}
      />
      <AppShell email={user.email} active="offers" breadcrumb={[{ label: 'Offers' }]}>
        <div>
          <h1 className="text-[22px] font-semibold tracking-[-0.025em] leading-tight">
            Offers
          </h1>
          <p className="mt-0.5 text-sm text-muted-foreground">
            Set a discount once. Agents can send it without asking again.
          </p>
        </div>

        {queryError ? (
          <Alert variant="destructive">
            <AlertCircle className="size-4" />
            <AlertDescription>Failed to load offers: {queryError.message}</AlertDescription>
          </Alert>
        ) : null}

        <OfferForm products={products} tiers={tiers} prices={prices} />

        <Card className="py-0 gap-0 overflow-hidden">
          <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border px-4 py-3">
            <CardTitle className="text-[13.5px] font-semibold">Saved Offers</CardTitle>
            <span className="text-xs text-muted-foreground tabular-nums">
              {offers.length} current and upcoming
            </span>
          </CardHeader>

          {offers.length === 0 ? (
            <div className="px-4 py-10 text-center text-sm text-muted-foreground">
              No current or upcoming Offers.
            </div>
          ) : (
            <Table>
              <TableHeader className="bg-sidebar">
                <TableRow className="hover:bg-transparent">
                  <TableHead className="px-4 text-xs font-medium text-muted-foreground">
                    Product
                  </TableHead>
                  <TableHead className="px-2 text-right text-xs font-medium text-muted-foreground">
                    Discount
                  </TableHead>
                  <TableHead className="hidden px-4 text-xs font-medium text-muted-foreground sm:table-cell">
                    Dates
                  </TableHead>
                  <TableHead className="px-4 text-xs font-medium text-muted-foreground">
                    Status
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {slicePage(offers, pages).map((offer) => {
                  const isActive = new Date(offer.starts_at) <= now;
                  const dates = formatOfferDates(offer);

                  return (
                    <TableRow key={offer.id} className="hover:bg-sidebar/70">
                      <TableCell className="px-4 py-3 whitespace-normal">
                        <span className="font-medium text-foreground">
                          {one(offer.products)?.name ?? 'Unknown product'}
                        </span>
                        <span className="mt-0.5 block text-xs text-muted-foreground sm:hidden">
                          {dates}
                        </span>
                      </TableCell>
                      <TableCell className="px-2 py-3 text-right tabular-nums">
                        {Number(offer.discount_pct)}%
                      </TableCell>
                      <TableCell className="hidden px-4 py-3 text-muted-foreground sm:table-cell">
                        {dates}
                      </TableCell>
                      <TableCell className="px-4 py-3">
                        <Badge variant="outline" className="gap-1.5 font-medium">
                          <span
                            aria-hidden="true"
                            className={cn(
                              'size-1.5 rounded-full shrink-0',
                              isActive ? 'bg-[var(--dot-green)]' : 'bg-[var(--dot-zinc)]'
                            )}
                          />
                          {isActive ? 'Active' : 'Scheduled'}
                        </Badge>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          )}
          <Pagination pages={pages} basePath="/offers" itemLabel="offers" />
        </Card>

        <p className="text-xs text-muted-foreground">
          If two Offers fit, the Buyer gets the bigger one, never both.
        </p>
      </AppShell>
    </>
  );
}
