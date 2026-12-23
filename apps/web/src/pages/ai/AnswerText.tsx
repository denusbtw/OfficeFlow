import { Fragment, type ReactNode } from "react";

/** A deliberately small, inert Markdown subset for model-generated text.
 * Everything is rendered as React text nodes; raw HTML, images, links and arbitrary
 * markup are never interpreted. We retain unrecognised Markdown as visible text.
 */
function inline(text: string): ReactNode[] {
  return text.split(/(\*\*[^*\n]+\*\*|`[^`\n]+`)/g).map((part, i) =>
    part.startsWith("**") && part.endsWith("**") && part.length > 4
      ? <strong key={i}>{part.slice(2, -2)}</strong>
      : part.startsWith("`") && part.endsWith("`") && part.length > 2
        ? <code key={i}>{part.slice(1, -1)}</code>
        : <Fragment key={i}>{part}</Fragment>);
}

export function AnswerText({ text }: { text: string }) {
  const lines = text.replace(/\r\n?/g, "\n").split("\n");
  const content: ReactNode[] = [];
  const listMatch = (line: string) => /^\s*(?:([-*+])|(\d+)\.)\s+(.+)$/.exec(line);
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    if (/^\s*```/.test(line)) {
      const start = i++;
      const code: string[] = [];
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) code.push(lines[i++]);
      if (i < lines.length) i++;
      content.push(<pre key={start}><code>{code.join("\n")}</code></pre>);
      continue;
    }
    const heading = /^\s*#{1,6}\s+(.+)$/.exec(line);
    if (heading) {
      content.push(<h3 key={i++}>{inline(heading[1])}</h3>);
      continue;
    }
    const first = listMatch(line);
    if (first) {
      const start = i;
      const ordered = !!first[2];
      const items: ReactNode[] = [];
      while (i < lines.length) {
        const match = listMatch(lines[i]);
        if (!match || !!match[2] !== ordered) break;
        items.push(<li key={i++}>{inline(match[3])}</li>);
      }
      content.push(ordered ? <ol key={start} start={Number(first[2])}>{items}</ol> : <ul key={start}>{items}</ul>);
      continue;
    }
    const start = i;
    const para = [lines[i++]];
    while (i < lines.length && lines[i].trim()
      && !/^\s*(?:#{1,6}\s|```)/.test(lines[i]) && !listMatch(lines[i])) para.push(lines[i++]);
    content.push(<p key={start}>{inline(para.join("\n"))}</p>);
  }
  return <div className="assistant-answer">{content}</div>;
}
