const BULLET_PREFIX = '- ';

type ReplyBlock = { kind: 'paragraph'; text: string } | { kind: 'list'; items: string[] };

function toBlocks(reply: string): ReplyBlock[] {
  const blocks: ReplyBlock[] = [];
  for (const line of reply.split('\n')) {
    if (line.startsWith(BULLET_PREFIX)) {
      const text = line.slice(BULLET_PREFIX.length).trim();
      const last = blocks[blocks.length - 1];
      if (last?.kind === 'list') {
        last.items.push(text);
      } else {
        blocks.push({ kind: 'list', items: [text] });
      }
    } else if (line.trim() !== '') {
      blocks.push({ kind: 'paragraph', text: line });
    }
  }
  return blocks;
}

export function ReplyText({ reply }: { reply: string }) {
  const blocks = toBlocks(reply);
  if (!blocks.some((block) => block.kind === 'list')) {
    return <p className="whitespace-pre-wrap break-words text-sm leading-relaxed">{reply}</p>;
  }
  return (
    <div className="space-y-2">
      {blocks.map((block, index) =>
        block.kind === 'list' ? (
          <ul key={index} className="list-disc space-y-1 pl-5 text-sm leading-relaxed marker:text-muted-foreground">
            {block.items.map((item, itemIndex) => (
              <li key={itemIndex} className="break-words">
                {item}
              </li>
            ))}
          </ul>
        ) : (
          <p key={index} className="break-words text-sm leading-relaxed">
            {block.text}
          </p>
        ),
      )}
    </div>
  );
}
