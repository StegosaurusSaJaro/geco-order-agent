import { AlertCircle } from 'lucide-react';
import type { Change, ChangeAction } from '@/app/questions/RecentChanges';
import { AppShell } from '@/components/AppShell';
import { LiveRefresh } from '@/components/LiveRefresh';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { one } from '@/lib/format';
import { parsePage } from '@/lib/pagination';
import { getSupabaseConfig, requireUser } from '@/lib/supabase';
import {
  KnowledgeView,
  type KnowledgeEntryItem,
  type KnowledgeFactItem,
  type KnowledgeHistoryItem,
  type KnowledgeLink,
} from './KnowledgeView';
import { FACT_LABELS, normalizeTopic, type ProductFactKey } from './topics';

export const dynamic = 'force-dynamic';

const RECENT_CHANGES_LIMIT = 10;

type RawEntryRow = {
  id: number;
  title: string;
  topic: string;
  answer: string;
  wordings: string | null;
  source: string | null;
  status: 'unconfirmed' | 'approved';
  check_again_on: string | null;
  created_at: string;
};

type RawLinkRow = {
  from_id: number;
  to_id: number;
  kind: 'conflicts_with' | 'related_to';
};

type RawChangeRow = {
  id: number;
  entry_id: number;
  action: ChangeAction;
  actor: string;
  at: string;
  knowledge_entries: { title: string } | { title: string }[] | null;
};

type RawFactRow = {
  sku: string;
  fact: ProductFactKey;
  value: 'yes' | 'no';
  confirmed_at: string | null;
  products: { name: string } | { name: string }[] | null;
};

type RawHistoryRow = {
  id: number;
  entry_id: number;
  action: ChangeAction;
  actor: string;
  at: string;
};

export default async function KnowledgePage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { supabase, user } = await requireUser();
  const requestedPage = parsePage(await searchParams);

  const [entriesRes, linksRes, changesRes, factsRes] = await Promise.all([
    supabase
      .from('knowledge_entries')
      .select('id, title, topic, answer, wordings, source, status, check_again_on, created_at')
      .eq('audience', 'buyers')
      .in('status', ['unconfirmed', 'approved'])
      .is('replaced_by', null)
      .order('id', { ascending: true }),
    supabase
      .from('knowledge_links')
      .select('from_id, to_id, kind')
      .in('kind', ['conflicts_with', 'related_to']),
    supabase
      .from('knowledge_log')
      .select('id, entry_id, action, actor, at, knowledge_entries(title)')
      .order('at', { ascending: false })
      .order('id', { ascending: false })
      .limit(RECENT_CHANGES_LIMIT),
    supabase
      .from('product_facts')
      .select('sku, fact, value, confirmed_at, products(name)')
      .neq('value', 'unknown')
      .order('sku', { ascending: true })
      .order('fact', { ascending: true }),
  ]);

  const rawEntries = (entriesRes.data ?? []) as unknown as RawEntryRow[];
  const entryIds = rawEntries.map((row) => row.id);

  const historyRes =
    !entriesRes.error && entryIds.length > 0
      ? await supabase
          .from('knowledge_log')
          .select('id, entry_id, action, actor, at')
          .in('entry_id', entryIds)
          .order('at', { ascending: false })
          .order('id', { ascending: false })
      : { data: [], error: null };

  const pageError = entriesRes.error ?? linksRes.error ?? changesRes.error ?? factsRes.error ?? historyRes.error;

  const entries: KnowledgeEntryItem[] = rawEntries.map((row) => ({
    ...row,
    topic: normalizeTopic(row.topic),
  }));

  const facts: KnowledgeFactItem[] = ((factsRes.data ?? []) as unknown as RawFactRow[]).map(
    (row) => ({
      sku: row.sku,
      fact: row.fact,
      value: row.value,
      confirmed: row.confirmed_at !== null,
      title: `${one(row.products)?.name ?? row.sku} · ${FACT_LABELS[row.fact]}`,
    })
  );

  const entryIdSet = new Set(entryIds);
  const links: KnowledgeLink[] = ((linksRes.data ?? []) as unknown as RawLinkRow[]).filter(
    (link) => entryIdSet.has(link.from_id) && entryIdSet.has(link.to_id)
  );

  const recentChanges: Change[] = ((changesRes.data ?? []) as unknown as RawChangeRow[]).map(
    (row) => ({
      id: row.id,
      action: row.action,
      actor: row.actor,
      at: row.at,
      title: one(row.knowledge_entries)?.title ?? `Entry ${row.entry_id}`,
    })
  );

  const historyByEntry: Record<number, KnowledgeHistoryItem[]> = {};
  for (const row of (historyRes.data ?? []) as unknown as RawHistoryRow[]) {
    const list = historyByEntry[row.entry_id] ?? [];
    list.push({
      id: row.id,
      entry_id: row.entry_id,
      action: row.action,
      actor: row.actor,
      at: row.at,
    });
    historyByEntry[row.entry_id] = list;
  }

  const lastChangeAt = recentChanges[0]?.at ?? null;

  return (
    <>
      <LiveRefresh
        {...getSupabaseConfig()}
        channelName="knowledge"
        subscriptions={[
          { table: 'knowledge_entries', event: '*' },
          { table: 'product_facts', event: '*' },
        ]}
      />
      <AppShell email={user.email} active="knowledge" breadcrumb={[{ label: 'Knowledge' }]}>
        <div>
          <h1 className="text-[22px] font-semibold tracking-[-0.025em] leading-tight">
            Knowledge
          </h1>
          <p className="mt-0.5 text-sm text-muted-foreground">
            Everything the bot may tell Buyers about how Iloilo Superb Mart works. Only confirmed answers reach
            Buyers.
          </p>
        </div>

        {pageError ? (
          <Alert variant="destructive">
            <AlertCircle className="size-4" />
            <AlertDescription>Failed to load knowledge: {pageError.message}</AlertDescription>
          </Alert>
        ) : (
          <KnowledgeView
            entries={entries}
            facts={facts}
            links={links}
            historyByEntry={historyByEntry}
            recentChanges={recentChanges}
            lastChangeAt={lastChangeAt}
            requestedPage={requestedPage}
          />
        )}
      </AppShell>
    </>
  );
}
