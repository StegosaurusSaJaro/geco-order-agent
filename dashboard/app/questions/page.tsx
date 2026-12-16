import { AlertCircle } from 'lucide-react';
import { AppShell } from '@/components/AppShell';
import { LiveRefresh } from '@/components/LiveRefresh';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Card, CardHeader, CardTitle } from '@/components/ui/card';
import { one } from '@/lib/format';
import { formatWaitingAge } from '@/lib/orders';
import { getSupabaseConfig, requireUser } from '@/lib/supabase';
import { cn } from '@/lib/utils';
import { QuestionForm, QuestionOutcome, type ProductFact, type QuestionKind } from './QuestionForm';
import {
  ConfirmButton,
  RelatedEntries,
  SavedList,
  StaffEntryForm,
  type SavedItem,
} from './SavedList';
import { RecentChanges, type Change, type ChangeAction } from './RecentChanges';

export const dynamic = 'force-dynamic';

const PAGE_SIZE = 1000;
const RECENT_SAVES_LIMIT = 10;
const RECENT_CHANGES_LIMIT = 10;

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

type ProductFactRow = {
  sku: string;
  fact: ProductFact;
  value: 'yes' | 'no';
  confirmed_at: string | null;
  products: NameJoin;
};

type KnowledgeEntryRow = {
  id: number;
  title: string;
  topic: string;
  answer: string;
  status: 'unconfirmed' | 'approved';
  created_at: string;
};

type RecentEntryRow = Omit<KnowledgeEntryRow, 'topic'>;

type LinkRow = {
  from_id: number;
  to_id: number;
  kind: 'conflicts_with' | 'derived_from' | 'related_to';
};

type LinkedEntryRow = {
  id: number;
  title: string;
  answer: string;
};

type ChangeRow = {
  id: number;
  entry_id: number;
  action: ChangeAction;
  actor: string;
  at: string;
  knowledge_entries: { title: string } | { title: string }[] | null;
};

type AnsweredFactRow = {
  sku: string;
  fact: ProductFact;
  answered_at: string;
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

function factTitle(row: { sku: string; fact: ProductFact; products: NameJoin }) {
  return `${one(row.products)?.name ?? row.sku} · ${FACT_LABELS[row.fact]}`;
}

export default async function QuestionsPage() {
  const { supabase, user } = await requireUser();
  const nowMs = Date.now();

  const [
    openRes,
    factsRes,
    unconfirmedEntriesRes,
    recentEntriesRes,
    answeredFactsRes,
    changesRes,
  ] = await Promise.all([
    readAll<OpenQuestionRow>(() =>
      supabase
        .from('open_questions')
        .select(
          'id, question, kind, sku, fact, food_safety, created_at, conversations(customers(name)), products(name)',
          { count: 'exact' }
        )
        .is('answered_at', null)
        .order('created_at', { ascending: true })
        .order('id', { ascending: true })
    ),
    supabase
      .from('product_facts')
      .select('sku, fact, value, confirmed_at, products(name)')
      .neq('value', 'unknown'),
    supabase
      .from('knowledge_entries')
      .select('id, title, topic, answer, status, created_at')
      .eq('status', 'unconfirmed')
      .is('replaced_by', null)
      .order('created_at', { ascending: true })
      .order('id', { ascending: true }),
    supabase
      .from('knowledge_entries')
      .select('id, title, answer, status, created_at')
      .neq('status', 'undone')
      .is('replaced_by', null)
      .order('created_at', { ascending: false })
      .order('id', { ascending: false })
      .limit(RECENT_SAVES_LIMIT),
    supabase
      .from('open_questions')
      .select('sku, fact, answered_at')
      .not('answered_at', 'is', null)
      .not('sku', 'is', null)
      .not('fact', 'is', null)
      .order('answered_at', { ascending: false }),
    supabase
      .from('knowledge_log')
      .select('id, entry_id, action, actor, at, knowledge_entries(title)')
      .order('at', { ascending: false })
      .order('id', { ascending: false })
      .limit(RECENT_CHANGES_LIMIT),
  ]);

  const queryError =
    openRes.error ??
    factsRes.error ??
    unconfirmedEntriesRes.error ??
    recentEntriesRes.error ??
    answeredFactsRes.error ??
    changesRes.error;

  const openRows = openRes.rows;
  const facts = (factsRes.data ?? []) as unknown as ProductFactRow[];
  const unconfirmedFacts = facts.filter((row) => row.confirmed_at === null);
  const unconfirmedEntries = (unconfirmedEntriesRes.data ?? []) as unknown as KnowledgeEntryRow[];
  const recentEntries = (recentEntriesRes.data ?? []) as unknown as RecentEntryRow[];
  const answeredFacts = (answeredFactsRes.data ?? []) as unknown as AnsweredFactRow[];
  const factSavedAt = new Map<string, string>();
  for (const row of answeredFacts) {
    const key = `${row.sku}\0${row.fact}`;
    if (!factSavedAt.has(key)) {
      factSavedAt.set(key, row.answered_at);
    }
  }
  const confirmCount = unconfirmedFacts.length + unconfirmedEntries.length;
  const changes = ((changesRes.data ?? []) as unknown as ChangeRow[]).map(
    (row): Change => ({
      id: row.id,
      action: row.action,
      actor: row.actor,
      at: row.at,
      title: one(row.knowledge_entries)?.title ?? `Entry ${row.entry_id}`,
    })
  );

  const linkedIds = [...new Set([...unconfirmedEntries, ...recentEntries].map((row) => row.id))];
  const idList = linkedIds.join(',');
  const linksRes = linkedIds.length
    ? await supabase
        .from('knowledge_links')
        .select('from_id, to_id, kind')
        .or(`from_id.in.(${idList}),to_id.in.(${idList})`)
    : { data: [], error: null };
  const links = (linksRes.data ?? []) as LinkRow[];
  const otherIds = [...new Set(links.flatMap((link) => [link.from_id, link.to_id]))];
  const linkedEntriesRes = otherIds.length
    ? await supabase
        .from('knowledge_entries')
        .select('id, title, answer')
        .neq('status', 'undone')
        .in('id', otherIds)
    : { data: [], error: null };
  const linkedEntryById = new Map(
    ((linkedEntriesRes.data ?? []) as LinkedEntryRow[]).map((row) => [row.id, row])
  );
  const conflictsByEntry = new Map<number, LinkedEntryRow[]>();
  const relatedByEntry = new Map<number, LinkedEntryRow[]>();
  const addLinked = (target: Map<number, LinkedEntryRow[]>, entryId: number, otherId: number) => {
    const other = linkedEntryById.get(otherId);
    const current = target.get(entryId) ?? [];
    if (other && !current.some((row) => row.id === otherId)) {
      target.set(entryId, [...current, other]);
    }
  };
  for (const link of links) {
    if (link.kind === 'conflicts_with') {
      addLinked(conflictsByEntry, link.from_id, link.to_id);
    } else if (link.kind === 'related_to') {
      addLinked(relatedByEntry, link.from_id, link.to_id);
      addLinked(relatedByEntry, link.to_id, link.from_id);
    }
  }
  const pageError = queryError ?? linksRes.error ?? linkedEntriesRes.error;

  const savedItems: SavedItem[] = [
    ...recentEntries.map((row): { savedAt: number; item: SavedItem } => ({
      savedAt: Date.parse(row.created_at),
      item: {
        key: `entry-${row.id}`,
        kind: 'entry',
        entryId: row.id,
        title: row.title,
        summary: row.answer,
        status: row.status,
        canUndo: true,
        related: relatedByEntry.get(row.id) ?? [],
      },
    })),
    ...facts.map((row): { savedAt: number; item: SavedItem } => {
      const answeredAt = factSavedAt.get(`${row.sku}\0${row.fact}`);
      return {
        savedAt: answeredAt ? Date.parse(answeredAt) : -1,
        item: {
          key: `fact-${row.sku}-${row.fact}`,
          kind: 'fact',
          sku: row.sku,
          fact: row.fact,
          title: factTitle(row),
          summary: row.value === 'yes' ? 'Yes' : 'No',
          value: row.value,
          confirmed: row.confirmed_at !== null,
          canUndo: true,
        },
      };
    }),
  ]
    .sort((a, b) => b.savedAt - a.savedAt)
    .slice(0, RECENT_SAVES_LIMIT)
    .map(({ item }) => item);

  return (
    <>
      <LiveRefresh
        {...getSupabaseConfig()}
        channelName="questions"
        subscriptions={[
          { table: 'open_questions', event: '*' },
          { table: 'product_facts', event: '*' },
          { table: 'knowledge_entries', event: '*' },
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
              {openRows.map((row) => {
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
        </Card>

        <Card className="py-0 gap-0 overflow-hidden">
          <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border px-4 py-3">
            <CardTitle className="text-[13.5px] font-semibold">
              Confirm before other Buyers see it
            </CardTitle>
            <span className="text-xs text-muted-foreground tabular-nums">
              {confirmCount} food safety
            </span>
          </CardHeader>

          {confirmCount === 0 ? (
            <div className="px-4 py-8 text-center text-sm text-muted-foreground">
              Nothing waiting for confirmation.
            </div>
          ) : (
            <ul className="divide-y divide-border">
              {unconfirmedFacts.map((row) => {
                const label = factTitle(row);
                return (
                  <li
                    key={`confirm-fact-${row.sku}-${row.fact}`}
                    className="flex flex-col gap-3 px-4 py-3.5 sm:flex-row sm:items-start sm:justify-between sm:gap-4"
                  >
                    <div className="min-w-0 break-words">
                      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                        <span className="text-sm font-semibold">{label}</span>
                        <Badge variant="outline">{row.value === 'yes' ? 'Yes' : 'No'}</Badge>
                      </div>
                      <p className="mt-0.5 text-xs text-muted-foreground">
                        Already answered. Other Buyers get it only after you confirm.
                      </p>
                    </div>
                    <ConfirmButton
                      target={{ kind: 'fact', sku: row.sku, fact: row.fact, value: row.value }}
                      label={label}
                    />
                  </li>
                );
              })}
              {unconfirmedEntries.map((row) => (
                <li
                  key={`confirm-entry-${row.id}`}
                  id={`entry-${row.id}`}
                  className="flex flex-col gap-3 px-4 py-3.5 sm:flex-row sm:items-start sm:justify-between sm:gap-4"
                >
                  <div className="min-w-0 break-words">
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                      <span className="text-sm font-semibold">{row.title}</span>
                      <Badge variant="outline">{row.topic}</Badge>
                    </div>
                    <p className="mt-1 text-sm break-words">“{row.answer}”</p>
                    {(conflictsByEntry.get(row.id) ?? []).map((other) => (
                      <p key={other.id} className="mt-1 text-xs text-destructive break-words">
                        Conflicts with:{' '}
                        <a href={`#entry-${other.id}`} className="font-medium underline underline-offset-2">
                          {other.title}
                        </a>{' '}
                        <span className="text-muted-foreground">“{other.answer}”</span>
                      </p>
                    ))}
                    <RelatedEntries entries={relatedByEntry.get(row.id) ?? []} />
                  </div>
                  <ConfirmButton target={{ kind: 'entry', entryId: row.id }} label={row.title} />
                </li>
              ))}
            </ul>
          )}
        </Card>

        <StaffEntryForm />

        <SavedList items={savedItems} />

        <RecentChanges changes={changes} />
      </AppShell>
    </>
  );
}
