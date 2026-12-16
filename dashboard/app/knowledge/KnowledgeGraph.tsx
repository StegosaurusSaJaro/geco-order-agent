'use client';

import { useEffect, useMemo, useRef, useState } from 'react';
import { Card, CardHeader, CardTitle } from '@/components/ui/card';
import type { KnowledgeEntryItem, KnowledgeLink } from './KnowledgeView';
import { TOPICS, TOPIC_COLORS, TOPIC_LABELS } from './topics';

export type KnowledgeGraphProps = {
  entries: KnowledgeEntryItem[];
  links: KnowledgeLink[];
  selectedId: number | null;
  onSelect: (id: number) => void;
};

type GraphNode = {
  entry: KnowledgeEntryItem;
  x: number;
  y: number;
  vx: number;
  vy: number;
  linkCount: number;
  fixed: boolean;
};

type GraphEdge = { fromId: number; toId: number; kind: 'conflicts_with' | 'related_to' };
type DragState = { id: number; startX: number; startY: number; moved: boolean };
type TooltipState = { title: string; x: number; y: number };

const W = 1100;
const H = 460;
const PAD = 24;
const MAX_TICKS = 180;
const MAX_DURATION_MS = 2200;
const TICKS_PER_FRAME = 2;

const clamp = (v: number, min: number, max: number) => Math.max(min, Math.min(max, v));

function createInitialNodes(entries: KnowledgeEntryItem[], counts: Map<number, number>): GraphNode[] {
  if (entries.length === 1) {
    const only = entries[0];
    return [{ entry: only, x: W / 2, y: H / 2, vx: 0, vy: 0, linkCount: counts.get(only.id) ?? 0, fixed: false }];
  }
  return entries.map((entry, index) => {
    const angle = (Math.max(0, TOPICS.indexOf(entry.topic)) / TOPICS.length) * Math.PI * 2;
    const jitter = ((index * 137.5) % 360) * (Math.PI / 180);
    const jr = 18 + (index % 5) * 6;
    return {
      entry,
      x: clamp(W / 2 + Math.cos(angle) * 260 + Math.cos(jitter) * jr, PAD, W - PAD),
      y: clamp(H / 2 + Math.sin(angle) * 150 + Math.sin(jitter) * jr, PAD, H - PAD),
      vx: 0,
      vy: 0,
      linkCount: counts.get(entry.id) ?? 0,
      fixed: false,
    };
  });
}

function stepSimulation(nodes: GraphNode[], edges: GraphEdge[], byId: Map<number, GraphNode>) {
  if (nodes.length <= 1) return;
  for (let i = 0; i < nodes.length; i += 1) {
    const a = nodes[i];
    for (let j = i + 1; j < nodes.length; j += 1) {
      const b = nodes[j];
      const dx = a.x - b.x;
      const dy = a.y - b.y;
      const d2 = Math.max(dx * dx + dy * dy, 1);
      const dist = Math.sqrt(d2);
      const f = 1800 / d2;
      a.vx += (dx * f) / dist;
      a.vy += (dy * f) / dist;
      b.vx -= (dx * f) / dist;
      b.vy -= (dy * f) / dist;
    }
    const angle = (Math.max(0, TOPICS.indexOf(a.entry.topic)) / TOPICS.length) * Math.PI * 2;
    a.vx += (W / 2 + Math.cos(angle) * 300 - a.x) * 0.004;
    a.vy += (H / 2 + Math.sin(angle) * 160 - a.y) * 0.004;
  }
  for (const edge of edges) {
    const a = byId.get(edge.fromId);
    const b = byId.get(edge.toId);
    if (!a || !b) continue;
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const d = Math.sqrt(dx * dx + dy * dy) || 1;
    const f = (d - 90) * 0.02;
    a.vx += (dx / d) * f;
    a.vy += (dy / d) * f;
    b.vx -= (dx / d) * f;
    b.vy -= (dy / d) * f;
  }
  for (const n of nodes) {
    if (n.fixed) continue;
    n.vx *= 0.6;
    n.vy *= 0.6;
    n.x = clamp(n.x + n.vx, PAD, W - PAD);
    n.y = clamp(n.y + n.vy, PAD, H - PAD);
  }
}

export function KnowledgeGraph({ entries, links, selectedId, onSelect }: KnowledgeGraphProps) {
  const { edges, linkCounts } = useMemo(() => {
    const entryIds = new Set(entries.map((e) => e.id));
    const seen = new Set<string>();
    const deduped: GraphEdge[] = [];
    const counts = new Map<number, number>();
    for (const link of links) {
      if (!entryIds.has(link.from_id) || !entryIds.has(link.to_id) || link.from_id === link.to_id) continue;
      const low = Math.min(link.from_id, link.to_id);
      const high = Math.max(link.from_id, link.to_id);
      const key = `${link.kind}:${low}:${high}`;
      if (seen.has(key)) continue;
      seen.add(key);
      deduped.push({ fromId: low, toId: high, kind: link.kind });
      counts.set(low, (counts.get(low) ?? 0) + 1);
      counts.set(high, (counts.get(high) ?? 0) + 1);
    }
    return { edges: deduped, linkCounts: counts };
  }, [entries, links]);

  const [nodes, setNodes] = useState<GraphNode[]>(() => createInitialNodes(entries, linkCounts));
  const [tooltip, setTooltip] = useState<TooltipState | null>(null);
  const svgRef = useRef<SVGSVGElement | null>(null);
  const nodesRef = useRef<GraphNode[]>(nodes);
  const byIdRef = useRef<Map<number, GraphNode>>(new Map(nodes.map((n) => [n.entry.id, n])));
  const dragRef = useRef<DragState | null>(null);

  useEffect(() => {
    const nextNodes = createInitialNodes(entries, linkCounts);
    const byId = new Map(nextNodes.map((n) => [n.entry.id, n]));
    nodesRef.current = nextNodes;
    byIdRef.current = byId;
    setNodes(nextNodes);
    setTooltip(null);
    if (nextNodes.length <= 1) return;

    let rafId = 0;
    let ticks = 0;
    const start = performance.now();
    const tick = () => {
      for (let k = 0; k < TICKS_PER_FRAME && ticks < MAX_TICKS; k += 1) {
        stepSimulation(nodesRef.current, edges, byIdRef.current);
        ticks += 1;
      }
      setNodes([...nodesRef.current]);
      if (ticks < MAX_TICKS && performance.now() - start < MAX_DURATION_MS) {
        rafId = requestAnimationFrame(tick);
      }
    };
    rafId = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(rafId);
  }, [entries, edges, linkCounts]);

  const toSvgPoint = (clientX: number, clientY: number) => {
    const svg = svgRef.current;
    if (!svg) return null;
    const rect = svg.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    return {
      svgX: clamp(((clientX - rect.left) / rect.width) * W, PAD, W - PAD),
      svgY: clamp(((clientY - rect.top) / rect.height) * H, PAD, H - PAD),
      relX: clientX - rect.left,
      relY: clientY - rect.top,
    };
  };

  return (
    <Card className="hidden min-[900px]:block py-0 gap-0 overflow-hidden" data-slot="knowledge-graph" aria-label="Knowledge graph">
      <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border px-4 py-3">
        <CardTitle className="text-[13.5px] font-semibold">Knowledge graph</CardTitle>
        <span className="text-xs text-muted-foreground">Drag a dot. Click it to open the answer.</span>
      </CardHeader>
      <div className="relative">
        {entries.length === 0 ? (
          <div className="flex h-[460px] items-center justify-center bg-[#fbfbf9] text-sm text-muted-foreground">No answers to display.</div>
        ) : (
          <svg
            ref={svgRef}
            viewBox={`0 0 ${W} ${H}`}
            className="block h-[460px] w-full bg-[#fbfbf9] select-none touch-none"
            onPointerMove={(ev) => {
              const drag = dragRef.current;
              const pt = toSvgPoint(ev.clientX, ev.clientY);
              if (!pt || !drag) return;
              if (Math.hypot(ev.clientX - drag.startX, ev.clientY - drag.startY) > 4) drag.moved = true;
              const node = byIdRef.current.get(drag.id);
              if (!node) return;
              node.x = pt.svgX;
              node.y = pt.svgY;
              setNodes([...nodesRef.current]);
              setTooltip({ title: node.entry.title, x: pt.relX + 12, y: pt.relY + 12 });
            }}
            onPointerUp={() => {
              const drag = dragRef.current;
              if (!drag) return;
              const node = byIdRef.current.get(drag.id);
              if (node) node.fixed = false;
              dragRef.current = null;
              if (!drag.moved) onSelect(drag.id);
            }}
            onPointerLeave={() => {
              const drag = dragRef.current;
              if (drag) {
                const node = byIdRef.current.get(drag.id);
                if (node) node.fixed = false;
                dragRef.current = null;
              }
              setTooltip(null);
            }}
          >
            {edges.map((edge) => {
              const a = byIdRef.current.get(edge.fromId);
              const b = byIdRef.current.get(edge.toId);
              if (!a || !b) return null;
              const isConflict = edge.kind === 'conflicts_with';
              return <line key={`${edge.kind}-${edge.fromId}-${edge.toId}`} x1={a.x} y1={a.y} x2={b.x} y2={b.y} stroke={isConflict ? '#dc2626' : '#c9cac4'} strokeWidth={isConflict ? 2.5 : 1.2} />;
            })}
            {nodes.map((node) => {
              const r = 7 + Math.min(node.linkCount, 8) * 1.5;
              const color = TOPIC_COLORS[node.entry.topic];
              const isSelected = node.entry.id === selectedId;
              const isApproved = node.entry.status === 'approved';
              return (
                <circle
                  key={node.entry.id}
                  cx={node.x}
                  cy={node.y}
                  r={r}
                  fill={isApproved ? color : '#fff'}
                  stroke={isSelected ? '#181b31' : color}
                  strokeWidth={isSelected ? 3 : 2}
                  strokeDasharray={isApproved ? undefined : '3 2'}
                  className="cursor-pointer"
                  onPointerDown={(ev) => {
                    ev.stopPropagation();
                    ev.currentTarget.setPointerCapture(ev.pointerId);
                    node.fixed = true;
                    dragRef.current = { id: node.entry.id, startX: ev.clientX, startY: ev.clientY, moved: false };
                  }}
                  onPointerEnter={(ev) => {
                    const pt = toSvgPoint(ev.clientX, ev.clientY);
                    if (pt) setTooltip({ title: node.entry.title, x: pt.relX + 12, y: pt.relY + 12 });
                  }}
                  onPointerMove={(ev) => {
                    if (dragRef.current) return;
                    const pt = toSvgPoint(ev.clientX, ev.clientY);
                    if (pt) setTooltip({ title: node.entry.title, x: pt.relX + 12, y: pt.relY + 12 });
                  }}
                  onPointerLeave={() => {
                    if (!dragRef.current) setTooltip(null);
                  }}
                />
              );
            })}
          </svg>
        )}
        {tooltip ? <div className="pointer-events-none absolute rounded-md bg-[#181b31] px-2 py-1 text-xs text-white shadow-sm" style={{ left: tooltip.x, top: tooltip.y }}>{tooltip.title}</div> : null}
      </div>
      <div className="flex flex-wrap gap-4 px-[18px] pt-3 pb-[14px] text-xs text-muted-foreground">
        {TOPICS.map((topic) => (
          <span key={topic} className="inline-flex items-center gap-1.5">
            <span aria-hidden="true" className="size-2 shrink-0 rounded-full" style={{ backgroundColor: TOPIC_COLORS[topic] }} />
            {TOPIC_LABELS[topic]}
          </span>
        ))}
        <span>Hollow dot = waiting</span>
        <span className="text-[#dc2626]">Red line = conflict</span>
      </div>
    </Card>
  );
}
