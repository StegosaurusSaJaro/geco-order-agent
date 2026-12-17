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
import { WordActions, WordOutcome, type ProductOption } from './WordActions';

export const dynamic = 'force-dynamic';

const UNRESOLVED_STATUSES = ['pending', 'taught'];
const DECIDED_STATUSES = ['approved', 'dismissed'];
const RECENT_DECISIONS_LIMIT = 10;
const RECENT_ROWS_FETCHED = 100;
const MAX_PRODUCT_CHOICES = 3;
const PAGE_SIZE = 1000;
const WORD_CHUNK_SIZE = 100;

type QuestionKind = 'did_you_mean' | 'not_sold' | 'general_word';

const KIND_LABELS: Record<QuestionKind, string> = {
  did_you_mean: 'Probably one product',
  not_sold: 'Not sold',
  general_word: 'General word',
};

const DISMISS_LABELS: Record<QuestionKind, string> = {
  did_you_mean: 'Reject',
  not_sold: 'Dismiss',
  general_word: 'Dismiss',
};

const PAST_DISMISS_LABELS: Record<QuestionKind, string> = {
  did_you_mean: 'Rejected',
  not_sold: 'Dismissed',
  general_word: 'Dismissed',
};

const PRODUCT_PREFIXES: Record<QuestionKind, string> = {
  did_you_mean: 'Probably means',
  not_sold: 'Offered instead:',
  general_word: 'Could be:',
};

type CustomerJoin = {
  name: string;
};

type WordLogRow = {
  id: number;
  customer_id: string;
  word: string;
  question_kind: QuestionKind;
  offered_skus: string[];
  chosen_sku: string | null;
  status: string;
  customers: CustomerJoin | CustomerJoin[] | null;
};

type ProductRow = ProductOption & {
  active: boolean;
};

type LearnedRow = {
  word: string;
  sku: string;
};

type LearnedNote = {
  text: string;
  inUse: boolean;
};

type WordAccountRow = {
  word: string;
  customer_id: string;
  sku: string;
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

function normalizedWord(word: string): string {
  return word.trim().toLowerCase();
}

function groupRows(
  rows: WordLogRow[],
  keyOf: (row: WordLogRow) => string
): WordLogRow[][] {
  const groups = new Map<string, WordLogRow[]>();
  for (const row of rows) {
    const key = keyOf(row);
    const group = groups.get(key);
    if (group) {
      group.push(row);
    } else {
      groups.set(key, [row]);
    }
  }
  return [...groups.values()];
}

function wordKey(row: WordLogRow): string {
  return JSON.stringify([normalizedWord(row.word), row.question_kind]);
}

function rankedSkus(group: WordLogRow[]): string[] {
  const scores = new Map<string, { chosen: number; offered: number }>();
  const scoreOf = (sku: string) => {
    const score = scores.get(sku) ?? { chosen: 0, offered: 0 };
    scores.set(sku, score);
    return score;
  };
  for (const row of group) {
    if (row.chosen_sku) scoreOf(row.chosen_sku).chosen += 1;
    for (const sku of row.offered_skus) scoreOf(sku).offered += 1;
  }
  return [...scores.entries()]
    .sort(([, a], [, b]) => b.chosen - a.chosen || b.offered - a.offered)
    .map(([sku]) => sku);
}

function askedBy(group: WordLogRow[]): string {
  const times = group.length === 1 ? '1 time' : `${group.length} times`;
  const accounts = new Set(group.map((row) => row.customer_id)).size;
  const who =
    accounts === 1
      ? (one(group[0].customers)?.name ?? '1 Account')
      : `${accounts} Accounts`;
  return `${times}, ${who}`;
}

function learnedNote(
  aliases: LearnedRow[],
  used: WordAccountRow[],
  products: Map<string, ProductRow>,
  customerNames: Map<string, string>,
  totalAccounts: number | null
): LearnedNote | null {
  if (aliases.length === 0 && used.length === 0) return null;
  if (used.length === 0) {
    return {
      text: 'The bot is not using this word for any Account.',
      inUse: false,
    };
  }
  const usedIds = new Set(used.map((row) => row.customer_id));
  const names = [
    ...new Set(used.map((row) => products.get(row.sku)?.name ?? row.sku)),
  ].join(', ');
  const who =
    usedIds.size === 1
      ? (customerNames.get(used[0].customer_id) ?? '1 Account')
      : totalAccounts !== null && usedIds.size === totalAccounts
        ? 'every Account'
        : `${usedIds.size} Accounts`;
  return {
    text: `The bot uses this word for ${who} as ${names}.`,
    inUse: true,
  };
}

export default async function WordsPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { supabase, user } = await requireUser();
  const requestedPage = parsePage(await searchParams);
  const columns =
    'id, customer_id, word, question_kind, offered_skus, chosen_sku, status, customers(name)';

  const [unresolvedRes, recentRes] = await Promise.all([
    readAll<WordLogRow>(() =>
      supabase
        .from('word_log')
        .select(columns, { count: 'exact' })
        .in('status', UNRESOLVED_STATUSES)
        .order('created_at', { ascending: true })
        .order('id', { ascending: true })
    ),
    supabase
      .from('word_log')
      .select(columns)
      .in('status', DECIDED_STATUSES)
      .order('reviewed_at', { ascending: false, nullsFirst: false })
      .order('id', { ascending: false })
      .limit(RECENT_ROWS_FETCHED),
  ]);

  const unresolvedRows = unresolvedRes.rows;
  const recentRows = (recentRes.data ?? []) as unknown as WordLogRow[];
  const decided = groupRows(recentRows, (row) => `${row.status}${wordKey(row)}`).slice(
    0,
    RECENT_DECISIONS_LIMIT
  );
  const rejectedRows = decided.flatMap(([row]) => (row.status === 'approved' ? [] : [row]));
  const checkedWords = [
    ...new Set([...unresolvedRows, ...rejectedRows].map((row) => normalizedWord(row.word))),
  ];
  const [learnedResults, wordAccountResults] = await Promise.all([
    Promise.all(
      Array.from(
        { length: Math.ceil(checkedWords.length / WORD_CHUNK_SIZE) },
        (_, chunk) =>
          readAll<LearnedRow>(() =>
            supabase
              .from('learned_aliases')
              .select('word, sku', { count: 'exact' })
              .in(
                'word',
                checkedWords.slice(
                  chunk * WORD_CHUNK_SIZE,
                  (chunk + 1) * WORD_CHUNK_SIZE
                )
              )
              .order('id', { ascending: true })
          )
      )
    ),
    Promise.all(
      Array.from(
        { length: Math.ceil(checkedWords.length / WORD_CHUNK_SIZE) },
        (_, chunk) =>
          readAll<WordAccountRow>(() =>
            supabase.rpc(
              'word_accounts',
              {
                p_words: checkedWords.slice(
                  chunk * WORD_CHUNK_SIZE,
                  (chunk + 1) * WORD_CHUNK_SIZE
                ),
              },
              { count: 'exact' }
            )
          )
      )
    ),
  ]);
  const learnedRows = learnedResults.flatMap((result) => result.rows);
  const wordAccountRows = wordAccountResults.flatMap((result) => result.rows);
  const accountIds = [...new Set(wordAccountRows.map((row) => row.customer_id))];
  const skus = [
    ...new Set([
      ...[...unresolvedRows, ...recentRows].flatMap((row) =>
        row.chosen_sku ? [row.chosen_sku, ...row.offered_skus] : row.offered_skus
      ),
      ...learnedRows.map((alias) => alias.sku),
      ...wordAccountRows.map((row) => row.sku),
    ]),
  ];
  const [productsRes, customersRes, customersCountRes] = await Promise.all([
    supabase.from('products').select('sku, name, active').in('sku', skus),
    accountIds.length > 0
      ? supabase.from('customers').select('id, name').in('id', accountIds)
      : Promise.resolve({ data: [], error: null }),
    supabase.from('customers').select('id', { count: 'exact', head: true }),
  ]);

  const queryError =
    unresolvedRes.error ??
    recentRes.error ??
    learnedResults.find((result) => result.error)?.error ??
    wordAccountResults.find((result) => result.error)?.error ??
    productsRes.error ??
    customersRes.error ??
    customersCountRes.error;
  const totalAccounts = customersCountRes.error ? null : customersCountRes.count;
  const products = new Map(
    ((productsRes.data ?? []) as unknown as ProductRow[]).map((row) => [row.sku, row])
  );
  const customerNames = new Map(
    ((customersRes.data ?? []) as unknown as { id: string; name: string }[]).map((row) => [
      row.id,
      row.name,
    ])
  );
  const unresolved = groupRows(unresolvedRows, wordKey).sort((a, b) => b.length - a.length);
  const pages = pageWindow(requestedPage, unresolved.length, LIST_PAGE_SIZE);
  const learnedNoteFor = (group: WordLogRow[]) => {
    const key = normalizedWord(group[0].word);
    return learnedNote(
      learnedRows.filter((alias) => normalizedWord(alias.word) === key),
      wordAccountRows.filter((row) => normalizedWord(row.word) === key),
      products,
      customerNames,
      totalAccounts
    );
  };

  return (
    <>
      <LiveRefresh
        {...getSupabaseConfig()}
        channelName="words"
        subscriptions={[{ table: 'word_log', event: '*' }]}
      />
      <AppShell email={user.email} active="words" breadcrumb={[{ label: 'Words' }]}>
        <div>
          <h1 className="text-[22px] font-semibold tracking-[-0.025em] leading-tight">
            Words
          </h1>
          <p className="mt-0.5 text-sm text-muted-foreground">
            What Buyers typed that the bot did not know.
          </p>
        </div>

        {queryError ? (
          <Alert variant="destructive">
            <AlertCircle className="size-4" />
            <AlertDescription>Failed to load words: {queryError.message}</AlertDescription>
          </Alert>
        ) : null}

        <Card className="py-0 gap-0 overflow-hidden">
          <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border px-4 py-3">
            <div className="flex items-center gap-2">
              <span
                aria-hidden="true"
                className="size-2 shrink-0 rounded-full bg-[var(--dot-amber)]"
              />
              <CardTitle className="text-[13.5px] font-semibold">Unresolved</CardTitle>
            </div>
            <span className="text-xs text-muted-foreground">Most frequent first</span>
          </CardHeader>

          <WordOutcome />
          {unresolved.length === 0 ? (
            <div className="px-4 py-8 text-center text-sm text-muted-foreground">
              No unknown words.
            </div>
          ) : (
            <ul className="divide-y divide-border">
              {slicePage(unresolved, pages).map((group) => {
                const { word, question_kind: kind } = group[0];
                const options = rankedSkus(group)
                  .flatMap((sku) => products.get(sku) ?? [])
                  .filter((product) => product.active)
                  .slice(0, MAX_PRODUCT_CHOICES)
                  .map(({ sku, name }) => ({ sku, name }));
                const canApprove = kind === 'did_you_mean' && options.length > 0;
                const names = options.map((product) => product.name).join(', ');
                const learned = learnedNoteFor(group);

                return (
                  <li
                    key={wordKey(group[0])}
                    className="flex flex-col gap-3 px-4 py-3.5 sm:flex-row sm:items-start sm:justify-between sm:gap-4"
                  >
                    <div className="min-w-0 break-words">
                      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                        <span className="min-w-0 max-w-full text-sm font-semibold break-words">
                          {word}
                        </span>
                        <Badge variant="outline">{KIND_LABELS[kind]}</Badge>
                        {learned ? (
                          <Badge variant="secondary">
                            {learned.inUse ? 'In use' : 'Not in use'}
                          </Badge>
                        ) : null}
                        <span className="text-xs text-muted-foreground tabular-nums">
                          {askedBy(group)}
                        </span>
                      </div>
                      <p className="mt-0.5 text-xs text-muted-foreground">
                        {names ? (
                          <>
                            {kind === 'did_you_mean' && options.length > 1
                              ? PRODUCT_PREFIXES.general_word
                              : PRODUCT_PREFIXES[kind]}{' '}
                            <span className="text-foreground">{names}</span>
                          </>
                        ) : (
                          'No active product to offer.'
                        )}
                      </p>
                      {learned ? (
                        <p className="mt-0.5 text-xs">
                          {learned.text} {DISMISS_LABELS[kind]} does not remove it.
                        </p>
                      ) : null}
                    </div>

                    <WordActions
                      ids={group.map((row) => row.id)}
                      word={word}
                      canApprove={canApprove}
                      dismissLabel={DISMISS_LABELS[kind]}
                      products={options}
                    />
                  </li>
                );
              })}
            </ul>
          )}
          <Pagination pages={pages} basePath="/words" itemLabel="words" />
        </Card>

        <p className="text-xs text-muted-foreground">
          Approve makes a word work for every Account. Unsold items and general words
          cannot be approved.
        </p>

        <Card className="py-0 gap-0 overflow-hidden">
          <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border px-4 py-3">
            <CardTitle className="text-[13.5px] font-semibold">Recent decisions</CardTitle>
            <span className="text-xs text-muted-foreground tabular-nums">
              Last {decided.length}
            </span>
          </CardHeader>

          {decided.length === 0 ? (
            <div className="px-4 py-10 text-center text-sm text-muted-foreground">
              No reviewed words yet.
            </div>
          ) : (
            <Table className="table-fixed">
              <TableHeader className="bg-sidebar">
                <TableRow className="hover:bg-transparent">
                  {['Word', 'Product', 'Outcome'].map((heading) => (
                    <TableHead
                      key={heading}
                      className={cn(
                        'px-2 text-xs font-medium text-muted-foreground sm:px-4',
                        heading === 'Outcome' && 'w-28 sm:w-32'
                      )}
                    >
                      {heading}
                    </TableHead>
                  ))}
                </TableRow>
              </TableHeader>
              <TableBody>
                {decided.map(([row]) => {
                  const isApproved = row.status === 'approved';
                  const sku = row.chosen_sku ?? row.offered_skus[0];
                  const outcome = isApproved
                    ? 'Approved'
                    : PAST_DISMISS_LABELS[row.question_kind];
                  const learned = isApproved ? null : learnedNoteFor([row]);

                  return (
                    <TableRow key={row.id} className="hover:bg-sidebar/70">
                      <TableCell className="px-2 py-3 font-medium whitespace-normal wrap-anywhere sm:px-4">
                        {row.word}
                        {learned ? (
                          <p className="mt-0.5 text-xs font-normal">
                            {learned.text} {DISMISS_LABELS[row.question_kind]} did not remove it.
                          </p>
                        ) : null}
                      </TableCell>
                      <TableCell className="px-2 py-3 whitespace-normal wrap-anywhere sm:px-4">
                        {(sku && products.get(sku)?.name) || '—'}
                      </TableCell>
                      <TableCell className="px-2 py-3 whitespace-normal wrap-anywhere sm:px-4">
                        <Badge variant="outline" className="gap-1.5 font-medium">
                          <span
                            aria-hidden="true"
                            className={cn(
                              'size-1.5 rounded-full shrink-0',
                              isApproved ? 'bg-[var(--dot-green)]' : 'bg-[var(--dot-zinc)]'
                            )}
                          />
                          {outcome}
                        </Badge>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          )}
        </Card>
      </AppShell>
    </>
  );
}
