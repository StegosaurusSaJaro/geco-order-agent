import { AlertCircle } from 'lucide-react';
import { AppShell } from '@/components/AppShell';
import { LiveRefresh } from '@/components/LiveRefresh';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Card, CardHeader, CardTitle } from '@/components/ui/card';
import { Pagination } from '@/components/Pagination';
import { one } from '@/lib/format';
import { LIST_PAGE_SIZE } from '@/lib/list-page-size';
import { formatWaitingAge } from '@/lib/orders';
import { pageWindow, parsePage, slicePage } from '@/lib/pagination';
import { getSupabaseConfig, requireUser } from '@/lib/supabase';
import { cn } from '@/lib/utils';
import { QuestionForm, QuestionOutcome, type ProductFact, type QuestionKind } from './QuestionForm';
import { StaffEntryForm } from './SavedList';

export const dynamic = 'force-dynamic';

const PAGE_SIZE = 1000;

const FACT_LABELS: Record<ProductFact, string> = {
  gluten_free: 'Gluten-free',
  contains_nuts: 'Contains nuts',
  halal: 'Halal',
};

type NameJoin = { name: string } | { name: string }[] | null;

type OpenQuestionRow = {
  id: number;
  question: string;
  kind: QuestionKind;
  sku: string | null;
  fact: ProductFact | null;
  food_safety: boolean;
  created_at: string;
  conversations: { customers: NameJoin } | { customers: NameJoin }[] | null;
  products: NameJoin;
};

type PageResult = {
  data: unknown;
  error: { message: string } | null;
  count?: number | null;
};

type PagedQuery = PromiseLike<PageResult> & {
  range(from: number, to: number): PromiseLike<PageResult>;
};

async function readAll<Row>(query: () => PagedQuery) {
  const rows: Row[] = [];
  let result = await query();
  for (;;) {
    const page = (result.data ?? []) as Row[];
    rows.push(...page);
    const more =
      typeof result.count === 'number'
        ? rows.length < result.count
        : page.length === PAGE_SIZE;
    if (result.error || page.length === 0 || !more) {
      return { rows, error: result.error };
    }
    result = await query().range(rows.length, rows.length + PAGE_SIZE - 1);
  }
}

export default async function QuestionsPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { supabase, user } = await requireUser();
  const requestedPage = parsePage(await searchParams);
  const nowMs = Date.now();

  const openRes = await readAll<OpenQuestionRow>(() =>
    supabase
      .from('open_questions')
      .select(
        'id, question, kind, sku, fact, food_safety, created_at, conversations(customers(name)), products(name)',
        { count: 'exact' }
      )
      .is('answered_at', null)
      .order('created_at', { ascending: true })
      .order('id', { ascending: true })
  );

  const pageError = openRes.error;
  const openRows = openRes.rows;
  const pages = pageWindow(requestedPage, openRows.length, LIST_PAGE_SIZE);

  return (
    <>
      <LiveRefresh
        {...getSupabaseConfig()}
        channelName="questions"
        subscriptions={[
          { table: 'open_questions', event: '*' },
        ]}
      />
      <AppShell email={user.email} active="questions" breadcrumb={[{ label: 'Questions' }]}>
        <div>
          <h1 className="text-[22px] font-semibold tracking-[-0.025em] leading-tight">
            Questions
          </h1>
          <p className="mt-0.5 text-sm text-muted-foreground">
            The bot did not know these. Answer once and it remembers.
          </p>
        </div>

        {pageError ? (
          <Alert variant="destructive">
            <AlertCircle className="size-4" />
            <AlertDescription>Failed to load questions: {pageError.message}</AlertDescription>
          </Alert>
        ) : null}

        <Card className="py-0 gap-0 overflow-hidden">
          <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border px-4 py-3">
            <div className="flex items-center gap-2">
              <span
                aria-hidden="true"
                className={cn(
                  'size-2 shrink-0 rounded-full',
                  openRows.length > 0 ? 'bg-[var(--dot-amber)]' : 'bg-[var(--dot-green)]'
                )}
              />
              <CardTitle className="text-[13.5px] font-semibold">Questions the bot missed</CardTitle>
            </div>
            <span className="text-xs text-muted-foreground tabular-nums">
              {openRows.length} open
            </span>
          </CardHeader>

          <QuestionOutcome />
          {openRows.length === 0 ? (
            <div className="px-4 py-8 text-center text-sm text-muted-foreground">
              No missed questions.
            </div>
          ) : (
            <ul className="divide-y divide-border">
              {slicePage(openRows, pages).map((row) => {
                const customerName = one(one(row.conversations)?.customers)?.name ?? 'Buyer';
                const productName = one(row.products)?.name ?? row.sku;
                const factLabel = row.fact ? FACT_LABELS[row.fact] : null;

                return (
                  <li
                    key={row.id}
                    className="flex flex-col gap-3 px-4 py-3.5 sm:flex-row sm:items-start sm:justify-between sm:gap-4"
                  >
                    <div className="min-w-0 break-words">
                      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                        <span className="text-sm font-semibold">{customerName}</span>
                        <Badge variant="outline">
                          {row.food_safety ? 'Food safety' : 'Policy'}
                        </Badge>
                        <span className="text-xs text-muted-foreground tabular-nums">
                          {formatWaitingAge(row.created_at, nowMs)}
                        </span>
                      </div>
                      <p className="mt-1 text-sm break-words">“{row.question}”</p>
                      {row.kind === 'product_fact' && (productName || factLabel) ? (
                        <p className="mt-0.5 text-xs text-muted-foreground">
                          {[productName, factLabel].filter(Boolean).join(' · ')}
                        </p>
                      ) : null}
                    </div>
                    <QuestionForm id={row.id} kind={row.kind} fact={row.fact} />
                  </li>
                );
              })}
            </ul>
          )}
          <Pagination pages={pages} basePath="/questions" itemLabel="questions" />
        </Card>

        <StaffEntryForm />
      </AppShell>
    </>
  );
}
