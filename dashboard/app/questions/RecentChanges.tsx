import { Card, CardHeader, CardTitle } from '@/components/ui/card';
import { formatDateTime } from '@/lib/format';

export type ChangeAction = 'save' | 'confirm' | 'undo' | 'replace';

export type Change = {
  id: number;
  action: ChangeAction;
  actor: string;
  at: string;
  title: string;
};

export const ACTION_LABELS: Record<ChangeAction, string> = {
  save: 'Saved',
  confirm: 'Confirmed',
  undo: 'Undone',
  replace: 'Replaced',
};

const CURATOR_ACTOR = 'curator';
const SYSTEM_ACTOR = 'system';

export function actorLabel(actor: string) {
  if (actor === CURATOR_ACTOR) return 'Curator';
  if (actor === SYSTEM_ACTOR) return 'System';
  return 'Staff';
}

export function RecentChanges({ changes }: { changes: Change[] }) {
  return (
    <Card className="py-0 gap-0 overflow-hidden">
      <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border px-4 py-3">
        <CardTitle className="text-[13.5px] font-semibold">Recent changes</CardTitle>
        <span className="text-xs text-muted-foreground tabular-nums">Last {changes.length}</span>
      </CardHeader>
      {changes.length === 0 ? (
        <div className="px-4 py-8 text-center text-sm text-muted-foreground">No changes yet.</div>
      ) : (
        <ul className="divide-y divide-border">
          {changes.map((change) => (
            <li key={change.id} className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 px-4 py-2.5 text-sm">
              <span className="font-medium">{ACTION_LABELS[change.action]}</span>
              <span className="min-w-0 break-words">{change.title}</span>
              <span className="ml-auto text-xs text-muted-foreground tabular-nums">
                {actorLabel(change.actor)} · {formatDateTime(change.at)}
              </span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
