'use client';

import { useEffect, useMemo, useState } from 'react';
import {
  ACTION_LABELS,
  RecentChanges,
  actorLabel,
  type Change,
  type ChangeAction,
} from '@/app/questions/RecentChanges';
import { Badge } from '@/components/ui/badge';
import { Card, CardHeader, CardTitle } from '@/components/ui/card';
import { formatDateTime } from '@/lib/format';
import { cn } from '@/lib/utils';
import { KnowledgeGraph } from './KnowledgeGraph';
import { TOPICS, TOPIC_LABELS, type KnowledgeTopic } from './topics';

const VIEW_STORAGE_KEY = 'kbView';

export type KnowledgeHistoryItem = {
  id: number;
  entry_id: number;
  action: ChangeAction;
  actor: string;
  at: string;
};

export type KnowledgeEntryItem = {
  id: number;
  title: string;
  topic: KnowledgeTopic;
  answer: string;
  wordings: string | null;
  source: string | null;
  status: 'unconfirmed' | 'approved';
  check_again_on: string | null;
  created_at: string;
};

export type KnowledgeLink = {
  from_id: number;
  to_id: number;
  kind: 'conflicts_with' | 'related_to';
};

export type KnowledgeViewProps = {
  entries: KnowledgeEntryItem[];
  links: KnowledgeLink[];
  historyByEntry: Record<number, KnowledgeHistoryItem[]>;
  recentChanges: Change[];
  lastChangeAt: string | null;
};

function formatCheckAgainDate(value: string | null | undefined): string {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
  return new Intl.DateTimeFormat('en-GB', {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
    timeZone: 'Asia/Manila',
  }).format(date);
}

export function KnowledgeView({
  entries,
  links,
  historyByEntry,
  recentChanges,
  lastChangeAt,
}: KnowledgeViewProps) {
  const orderedEntries = useMemo(() => {
    const rank = new Map<KnowledgeTopic, number>(TOPICS.map((t, i) => [t, i]));
    return [...entries].sort((a, b) => (rank.get(a.topic) ?? 99) - (rank.get(b.topic) ?? 99));
  }, [entries]);

  const entryById = useMemo(
    () => new Map<number, KnowledgeEntryItem>(orderedEntries.map((e) => [e.id, e])),
    [orderedEntries]
  );

  const { conflictsByEntry, relatedByEntry, conflictPairCount, linkCount } = useMemo(() => {
    const conflicts = new Map<number, number[]>();
    const related = new Map<number, number[]>();
    const seen = new Set<string>();
    let conflictPairs = 0;
    let totalLinks = 0;
    const add = (map: Map<number, number[]>, id: number, other: number) => {
      const cur = map.get(id) ?? [];
      if (!cur.includes(other)) map.set(id, [...cur, other]);
    };
    for (const link of links) {
      if (!entryById.has(link.from_id) || !entryById.has(link.to_id)) continue;
      const key = `${link.kind}:${Math.min(link.from_id, link.to_id)}:${Math.max(link.from_id, link.to_id)}`;
      if (link.kind === 'conflicts_with') {
        add(conflicts, link.from_id, link.to_id);
        add(conflicts, link.to_id, link.from_id);
        if (!seen.has(key)) {
          seen.add(key);
          conflictPairs += 1;
          totalLinks += 1;
        }
      } else {
        add(related, link.from_id, link.to_id);
        add(related, link.to_id, link.from_id);
        if (!seen.has(key)) {
          seen.add(key);
          totalLinks += 1;
        }
      }
    }
    return { conflictsByEntry: conflicts, relatedByEntry: related, conflictPairCount: conflictPairs, linkCount: totalLinks };
  }, [links, entryById]);

  const initialSelectedId = useMemo(
    () => orderedEntries.find((e) => (conflictsByEntry.get(e.id) ?? []).length > 0)?.id ?? orderedEntries[0]?.id ?? null,
    [orderedEntries, conflictsByEntry]
  );

  const [view, setView] = useState<'map' | 'graph'>('map');
  const [selectedTopic, setSelectedTopic] = useState<KnowledgeTopic | null>(null);
  const [selectedId, setSelectedId] = useState<number | null>(initialSelectedId);

  useEffect(() => {
    try {
      const saved = window.localStorage.getItem(VIEW_STORAGE_KEY);
      if (saved === 'map' || saved === 'graph') setView(saved);
    } catch {}
  }, []);

  const handleSetView = (next: 'map' | 'graph') => {
    setView(next);
    try {
      window.localStorage.setItem(VIEW_STORAGE_KEY, next);
    } catch {}
  };

  const activeSelectedId = selectedId !== null && entryById.has(selectedId) ? selectedId : initialSelectedId;
  const selectedEntry = activeSelectedId !== null ? (entryById.get(activeSelectedId) ?? null) : null;
  const filteredEntries = useMemo(
    () => (selectedTopic ? orderedEntries.filter((e) => e.topic === selectedTopic) : orderedEntries),
    [orderedEntries, selectedTopic]
  );

  const confirmedCount = orderedEntries.filter((e) => e.status === 'approved').length;
  const waitingCount = orderedEntries.length - confirmedCount;

  const entriesByTopic = useMemo(() => {
    const grouped = new Map<KnowledgeTopic, KnowledgeEntryItem[]>(TOPICS.map((t) => [t, []]));
    for (const entry of orderedEntries) grouped.get(entry.topic)?.push(entry);
    return grouped;
  }, [orderedEntries]);

  const selectEntry = (id: number) => {
    setSelectedId(id);
    setSelectedTopic(null);
  };

  const toEntries = (ids: number[]) =>
    ids.map((id) => entryById.get(id)).filter((item): item is KnowledgeEntryItem => Boolean(item));
  const selectedConflicts = selectedEntry ? toEntries(conflictsByEntry.get(selectedEntry.id) ?? []) : [];
  const selectedRelated = selectedEntry ? toEntries(relatedByEntry.get(selectedEntry.id) ?? []) : [];
  const selectedWordings = selectedEntry?.wordings
    ? selectedEntry.wordings.split(/\r?\n/).map((s) => s.trim()).filter(Boolean)
    : [];
  const selectedHistory = selectedEntry ? (historyByEntry[selectedEntry.id] ?? []) : [];

  return (
    <>
      <div className="flex flex-wrap gap-x-4.5 gap-y-1.5 text-[13px] text-muted-foreground">
        <span><b className="font-mono text-[13px] font-semibold text-foreground tabular-nums">{confirmedCount}</b> confirmed</span>
        <span><b className="font-mono text-[13px] font-semibold text-foreground tabular-nums">{waitingCount}</b> waiting for you</span>
        <span><b className="font-mono text-[13px] font-semibold text-foreground tabular-nums">{conflictPairCount}</b> {conflictPairCount === 1 ? 'conflict' : 'conflicts'}</span>
        <span><b className="font-mono text-[13px] font-semibold text-foreground tabular-nums">{linkCount}</b> {linkCount === 1 ? 'link' : 'links'}</span>
        <span>Last change <b className="font-mono text-[13px] font-semibold text-foreground tabular-nums">{formatDateTime(lastChangeAt)}</b></span>
      </div>

      <div className="hidden min-[900px]:flex items-center gap-3 flex-wrap">
        <div className="inline-flex rounded-lg bg-sidebar p-[3px]" role="tablist" aria-label="View">
          {(['map', 'graph'] as const).map((tab) => (
            <button
              key={tab}
              type="button"
              role="tab"
              aria-selected={view === tab}
              onClick={() => handleSetView(tab)}
              className={cn(
                'h-[30px] rounded-md px-3.5 text-sm font-medium transition-colors cursor-pointer',
                view === tab ? 'bg-card text-foreground shadow-xs' : 'text-muted-foreground hover:text-foreground'
              )}
            >
              {tab === 'map' ? 'Topic map' : 'Graph'}
            </button>
          ))}
        </div>
        <span className="text-xs text-muted-foreground">Your choice is remembered on this device</span>
      </div>

      {view === 'map' ? (
      <Card className="hidden min-[900px]:block py-0 gap-0 overflow-hidden" data-slot="topic-map">
        <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border px-4 py-3">
          <CardTitle className="text-[13.5px] font-semibold">Topic map</CardTitle>
          <span className="text-xs text-muted-foreground">Click a topic to list its answers</span>
        </CardHeader>
        <div className="p-[18px]">
          <div className="grid grid-cols-4 gap-4">
            {TOPICS.map((topic) => {
              const topicEntries = entriesByTopic.get(topic) ?? [];
              const topicWaiting = topicEntries.filter((e) => e.status === 'unconfirmed').length;
              const topicConflicts = topicEntries.filter((e) => (conflictsByEntry.get(e.id) ?? []).length > 0).length;
              const isActive = selectedTopic === topic;
              return (
                <button
                  key={topic}
                  type="button"
                  aria-pressed={isActive}
                  onClick={() => setSelectedTopic((cur) => (cur === topic ? null : topic))}
                  className={cn(
                    'flex min-h-[138px] cursor-pointer flex-col gap-1.5 rounded-[10px] border border-border bg-card p-3 text-left transition-[box-shadow,border-color] hover:shadow-[0_2px_8px_rgba(0,0,0,0.08)]',
                    isActive && 'border-[#181b31] ring-1 ring-[#181b31]'
                  )}
                >
                  <div className="flex items-center gap-2 text-[13.5px] font-semibold">
                    <span>{TOPIC_LABELS[topic]}</span>
                    <span className="ml-auto font-mono text-xs font-medium text-muted-foreground tabular-nums">{topicEntries.length}</span>
                  </div>
                  {topicEntries.length > 0 ? (
                    <ul className="flex flex-col gap-[3px] text-xs">
                      {topicEntries.slice(0, 4).map((entry) => (
                        <li key={entry.id} className="flex items-center gap-1.5 min-w-0">
                          <span aria-hidden="true" className="size-1.5 shrink-0 rounded-full" style={{ backgroundColor: entry.status === 'approved' ? '#16a34a' : '#ffc80b' }} />
                          <span className="truncate">{entry.title}</span>
                        </li>
                      ))}
                    </ul>
                  ) : null}
                  {topicEntries.length > 4 ? <span className="text-xs text-muted-foreground">+{topicEntries.length - 4} more</span> : null}
                  {topicWaiting > 0 ? <span className="text-xs font-medium text-amber-800">{topicWaiting} waiting</span> : null}
                  {topicConflicts > 0 ? <span className="flex items-center gap-1.5 text-xs font-medium text-[#dc2626]">! {topicConflicts} {topicConflicts === 1 ? 'conflict' : 'conflicts'}</span> : null}
                </button>
              );
            })}
          </div>
        </div>
        <div className="flex flex-wrap gap-4 px-[18px] pb-[14px] text-xs text-muted-foreground">
          <span className="inline-flex items-center gap-1.5"><span aria-hidden="true" className="size-2 shrink-0 rounded-full bg-[#16a34a]" />Confirmed</span>
          <span className="inline-flex items-center gap-1.5"><span aria-hidden="true" className="size-2 shrink-0 rounded-full bg-[#ffc80b]" />Waiting for Confirm</span>
          <span className="inline-flex items-center gap-1.5 text-[#dc2626]">! Conflict with another answer</span>
        </div>
      </Card>
      ) : (
        <KnowledgeGraph entries={orderedEntries} links={links} selectedId={activeSelectedId} onSelect={selectEntry} />
      )}

      <div className="grid grid-cols-1 min-[900px]:grid-cols-[minmax(0,1fr)_380px] gap-5 items-start">
        <Card className="py-0 gap-0 overflow-hidden" aria-label="Answers">
          <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border px-4 py-3">
            <CardTitle className="text-[13.5px] font-semibold">{selectedTopic ? TOPIC_LABELS[selectedTopic] : 'All answers'}</CardTitle>
            <span className="text-xs text-muted-foreground tabular-nums">{filteredEntries.length} {filteredEntries.length === 1 ? 'answer' : 'answers'}</span>
          </CardHeader>
          {filteredEntries.length === 0 ? (
            <div className="px-4 py-8 text-center text-sm text-muted-foreground">No answers yet.</div>
          ) : (
            <div>
              {filteredEntries.map((entry, index) => {
                const prev = index > 0 ? filteredEntries[index - 1] : null;
                const showTopic = selectedTopic === null && (!prev || prev.topic !== entry.topic);
                const hasConflict = (conflictsByEntry.get(entry.id) ?? []).length > 0;
                const relatedCount = (relatedByEntry.get(entry.id) ?? []).length;
                return (
                  <div key={entry.id}>
                    {showTopic ? <div className="border-t border-border bg-sidebar px-4 py-1.5 text-[11px] font-medium text-muted-foreground">{TOPIC_LABELS[entry.topic]}</div> : null}
                    <button
                      type="button"
                      onClick={() => setSelectedId(entry.id)}
                      className={cn('block w-full border-t border-border px-4 py-3 text-left transition-colors cursor-pointer hover:bg-sidebar/70', selectedEntry?.id === entry.id && 'bg-sidebar')}
                    >
                      <div className="flex items-center gap-2 font-medium">
                        <span className="min-w-0 break-words">{entry.title}</span>
                        {entry.status === 'unconfirmed' ? (
                          <Badge variant="outline" className="ml-auto border-amber-300 bg-amber-50 text-amber-950">
                            <span aria-hidden="true" className="size-1.5 rounded-full bg-[var(--dot-amber)]" />
                            Waiting
                          </Badge>
                        ) : null}
                      </div>
                      <div className="mt-0.5 text-xs text-muted-foreground">
                        {hasConflict ? <span className="text-destructive">Conflicts with an answer · </span> : null}
                        {relatedCount} related
                      </div>
                    </button>
                  </div>
                );
              })}
            </div>
          )}
        </Card>

        <Card className="py-0 gap-0 overflow-hidden min-[900px]:sticky min-[900px]:top-5" aria-label="Answer detail">
          {!selectedEntry ? (
            <div className="px-4 py-8 text-center text-sm text-muted-foreground">Select an answer to view details.</div>
          ) : (
            <>
              <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border px-4 py-3">
                <CardTitle className="text-[13.5px] font-semibold">{selectedEntry.title}</CardTitle>
                <span className="shrink-0 text-xs text-muted-foreground">{TOPIC_LABELS[selectedEntry.topic]}</span>
              </CardHeader>
              <div className="flex flex-col gap-3.5 p-4">
                <div className="rounded-md border border-border bg-sidebar/60 px-3 py-2 text-sm break-words">“{selectedEntry.answer}”</div>
                {selectedConflicts.map((other) => (
                  <div key={other.id} className="rounded-lg border border-red-200 bg-[var(--destructive-soft)] px-3 py-2.5 text-[13px] text-red-900">
                    <div>
                      <span className="font-semibold">Conflicts with:</span>{' '}
                      <button type="button" onClick={() => selectEntry(other.id)} className="font-medium text-red-900 underline underline-offset-2 cursor-pointer">{other.title}</button>
                    </div>
                    <p className="mt-1 break-words">“{other.answer}”</p>
                    <p className="mt-1 text-red-950/80">Settle it on Questions before you confirm.</p>
                  </div>
                ))}
                <div>
                  <div className="mb-1.5 text-xs text-muted-foreground">Other ways Buyers ask</div>
                  {selectedWordings.length === 0 ? (
                    <span className="text-[13px] text-muted-foreground">None</span>
                  ) : (
                    <div className="flex flex-wrap gap-1.5">
                      {selectedWordings.map((w, i) => <span key={`${i}-${w}`} className="rounded-full border border-border px-2.5 py-0.5 text-xs">{w}</span>)}
                    </div>
                  )}
                </div>
                <div className="flex items-baseline gap-2 text-[13px]">
                  <span className="shrink-0 text-xs text-muted-foreground">Related</span>
                  {selectedRelated.length === 0 ? (
                    <span className="text-muted-foreground">None</span>
                  ) : (
                    <span className="flex flex-wrap gap-x-1.5 gap-y-0.5">
                      {selectedRelated.map((other, i) => (
                        <span key={other.id}>
                          <button type="button" onClick={() => selectEntry(other.id)} className="text-foreground underline underline-offset-2 cursor-pointer">{other.title}</button>
                          {i < selectedRelated.length - 1 ? ',' : ''}
                        </span>
                      ))}
                    </span>
                  )}
                </div>
                <dl className="grid grid-cols-[110px_1fr] gap-x-3 gap-y-1.5 text-[13px]">
                  <dt className="text-muted-foreground">Status</dt>
                  <dd>{selectedEntry.status === 'approved' ? 'Confirmed, Buyers get this' : 'Waiting for Confirm, Buyers do not get this yet'}</dd>
                  <dt className="text-muted-foreground">Source</dt>
                  <dd className="break-words">{selectedEntry.source || '—'}</dd>
                  <dt className="text-muted-foreground">Check again by</dt>
                  <dd className="tabular-nums">{formatCheckAgainDate(selectedEntry.check_again_on)}</dd>
                </dl>
                <div>
                  <div className="mb-1.5 text-xs text-muted-foreground">History</div>
                  {selectedHistory.length === 0 ? (
                    <p className="text-[12.5px] text-muted-foreground">No history yet.</p>
                  ) : (
                    <ul className="flex flex-col gap-1.5 text-[12.5px]">
                      {selectedHistory.map((item) => (
                        <li key={item.id} className="flex items-baseline gap-2">
                          <span>{ACTION_LABELS[item.action]} by {actorLabel(item.actor)}</span>
                          <span className="ml-auto font-mono text-xs text-muted-foreground tabular-nums whitespace-nowrap">{formatDateTime(item.at)}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </div>
            </>
          )}
        </Card>
      </div>

      <p className="text-xs text-muted-foreground">Read only. Confirm and Undo stay on Inbox › Questions.</p>
      <RecentChanges changes={recentChanges} />
    </>
  );
}
