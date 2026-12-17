import { cache, Suspense } from 'react';
import type { PageKey } from '@/components/AppShell';
import { createSupabaseServerClient } from '@/lib/supabase';
import { cn } from '@/lib/utils';

type NavCountPlacement = 'sidebar' | 'phone' | 'tab';

type NavCountProps = {
  pages: PageKey[];
  placement: NavCountPlacement;
};

const PILL_CLASSES =
  'relative inline-block rounded-full px-1.5 font-mono text-[11px] font-medium leading-[1.5] tabular-nums';

const PLACEMENT_CLASSES: Record<NavCountPlacement, string> = {
  sidebar: cn(PILL_CLASSES, 'ml-auto bg-foreground text-background'),
  phone: 'relative ml-1 tabular-nums',
  tab: cn(PILL_CLASSES, 'bg-sidebar-accent text-foreground'),
};

const UNRESOLVED_WORD_STATUSES = ['pending', 'taught'];
const WORD_PAGE_SIZE = 1000;

type SupabaseServerClient = Awaited<
  ReturnType<typeof createSupabaseServerClient>
>;

async function countUnresolvedWords(
  supabase: SupabaseServerClient
): Promise<number> {
  const groups = new Set<string>();
  let fetched = 0;
  for (;;) {
    const { data, count, error } = await supabase
      .from('word_log')
      .select('word, question_kind', { count: 'exact' })
      .in('status', UNRESOLVED_WORD_STATUSES)
      .order('id', { ascending: true })
      .range(fetched, fetched + WORD_PAGE_SIZE - 1);
    if (error) {
      return 0;
    }
    for (const row of data) {
      groups.add(
        JSON.stringify([row.word.trim().toLowerCase(), row.question_kind])
      );
    }
    fetched += data.length;
    if (data.length === 0 || fetched >= (count ?? 0)) {
      return groups.size;
    }
  }
}

const getWaitingCounts = cache(
  async (): Promise<Partial<Record<PageKey, number>>> => {
    const supabase = await createSupabaseServerClient();
    const exactCountOnly = { count: 'exact', head: true } as const;
    const [
      openQuestions,
      unconfirmedAnswers,
      unconfirmedFacts,
      words,
      flagged,
      signups,
      team,
    ] = await Promise.all([
      supabase
        .from('open_questions')
        .select('id', exactCountOnly)
        .is('answered_at', null),
      supabase
        .from('knowledge_entries')
        .select('id', exactCountOnly)
        .eq('audience', 'buyers')
        .eq('status', 'unconfirmed')
        .is('replaced_by', null),
      supabase
        .from('product_facts')
        .select('sku', exactCountOnly)
        .neq('value', 'unknown')
        .is('confirmed_at', null),
      countUnresolvedWords(supabase),
      supabase
        .from('screening_log')
        .select('id', exactCountOnly)
        .eq('status', 'held'),
      supabase
        .from('signups')
        .select('id', exactCountOnly)
        .eq('status', 'pending'),
      supabase
        .from('supplier_orders')
        .select('id', exactCountOnly)
        .eq('status', 'waiting'),
    ]);

    const knowledge =
      unconfirmedAnswers.error || unconfirmedFacts.error
        ? 0
        : (unconfirmedAnswers.count ?? 0) + (unconfirmedFacts.count ?? 0);

    return {
      questions: openQuestions.error ? 0 : (openQuestions.count ?? 0),
      knowledge,
      words,
      flagged: flagged.count ?? 0,
      signups: signups.count ?? 0,
      team: team.count ?? 0,
    };
  }
);

async function WaitingCount({ pages, placement }: NavCountProps) {
  const counts = await getWaitingCounts();
  const total = pages.reduce((sum, page) => sum + (counts[page] ?? 0), 0);

  if (total === 0) {
    return null;
  }

  return (
    <span className={PLACEMENT_CLASSES[placement]}>
      {placement === 'phone' ? `(${total})` : total}
      <span className="sr-only"> waiting</span>
    </span>
  );
}

export function NavCount(props: NavCountProps) {
  return (
    <Suspense fallback={null}>
      <WaitingCount {...props} />
    </Suspense>
  );
}
