const BULLET_PREFIX = '- ';
const SHORT_VALUE_MAX = 24;
const NOTE_RE = /^(?:Note:|And \d+ more\.$)/i;

type ReplyBlock =
  | { kind: 'paragraph'; text: string }
  | { kind: 'note'; text: string }
  | { kind: 'kvList'; rows: Array<{ label: string; value: string }> }
  | { kind: 'list'; items: string[] };

function parseSection(raw: string): ReplyBlock[] {
  const blocks: ReplyBlock[] = [];
  for (const line of raw.split('\n')) {
    if (line.startsWith(BULLET_PREFIX)) {
      const text = line.slice(BULLET_PREFIX.length).trim();
      const last = blocks[blocks.length - 1];
      const sep = NOTE_RE.test(text) ? -1 : text.indexOf(': ');
      if (NOTE_RE.test(text)) blocks.push({ kind: 'note', text });
      else if (sep !== -1) {
        const row = { label: text.slice(0, sep), value: text.slice(sep + 2) };
        if (last?.kind === 'kvList') last.rows.push(row);
        else blocks.push({ kind: 'kvList', rows: [row] });
      } else if (last?.kind === 'list') last.items.push(text);
      else blocks.push({ kind: 'list', items: [text] });
    } else if (line.trim() !== '') blocks.push({ kind: 'paragraph', text: line });
  }
  return blocks;
}

export function ReplyText({ reply }: { reply: string }) {
  const sections = reply.split(/\n\s*\n/).map(parseSection).filter((b) => b.length > 0);
  if (sections.length === 0) return null;
  return (
    <div className="space-y-3">
      {sections.map((blocks, sIdx) => {
        let firstPara = true;
        return (
          <div key={sIdx} className={sIdx > 0 ? 'space-y-2 border-t border-border/70 pt-3' : 'space-y-2'}>
            {blocks.map((b, i) => {
              if (b.kind === 'paragraph') {
                const lead = firstPara;
                firstPara = false;
                return <p key={i} className={lead ? 'whitespace-pre-wrap break-words text-[15px] font-medium leading-snug text-foreground' : 'whitespace-pre-wrap break-words text-sm leading-relaxed text-foreground'}>{b.text}</p>;
              }
              if (b.kind === 'note') return <p key={i} className="break-words text-xs leading-relaxed text-muted-foreground">{b.text}</p>;
              if (b.kind === 'kvList') return (
                <div key={i} className="divide-y divide-border/50">
                  {b.rows.map((r, ri) => r.value.length <= SHORT_VALUE_MAX ? (
                    <div key={ri} className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-0.5 py-1 text-sm">
                      <span className="min-w-0 break-words text-muted-foreground">{r.label}:</span>
                      <span className="max-w-full break-words text-right font-medium tabular-nums text-foreground">{r.value}</span>
                    </div>
                  ) : (
                    <div key={ri} className="space-y-0.5 py-1 text-sm">
                      <div className="break-words font-medium text-foreground">{r.label}:</div>
                      <div className="break-words tabular-nums text-muted-foreground">{r.value}</div>
                    </div>
                  ))}
                </div>
              );
              return <ul key={i} className="list-disc space-y-1 pl-5 text-sm leading-relaxed marker:text-muted-foreground">{b.items.map((item, ii) => <li key={ii} className="break-words">{item}</li>)}</ul>;
            })}
          </div>
        );
      })}
    </div>
  );
}
