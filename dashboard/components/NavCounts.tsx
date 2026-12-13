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
  'inline-block rounded-full px-1.5 font-mono text-[11px] font-medium leading-[1.5] tabular-nums';

const PLACEMENT_CLASSES: Record<NavCountPlacement, string> = {
  sidebar: cn(PILL_CLASSES, 'ml-auto bg-foreground text-background'),
  phone: 'ml-1 tabular-nums',
  tab: cn(PILL_CLASSES, 'bg-sidebar-accent text-foreground'),
};

const getWaitingCounts = cache(
  async (): Promise<Partial<Record<PageKey, number>>> => {
    const supabase = await createSupabaseServerClient();
    const exactCountOnly = { count: 'exact', head: true } as const;
    const [flagged, signups] = await Promise.all([
      supabase
        .from('screening_log')
        .select('id', exactCountOnly)
        .eq('status', 'held'),
      supabase
        .from('signups')
        .select('id', exactCountOnly)
        .eq('status', 'pending'),
    ]);

    return { flagged: flagged.count ?? 0, signups: signups.count ?? 0 };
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
