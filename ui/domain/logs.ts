export type LogBuffer = { lines: string[]; first: number };

const capacity = 40;

export function appendLog({ lines, first }: LogBuffer, line: string): LogBuffer {
  return {
    lines: [...lines, line].slice(-capacity),
    first: first + Number(lines.length === capacity),
  };
}

export function logPage({ lines, first }: LogBuffer, cursor: number | undefined, height: number) {
  const tail = Math.max(first, first + lines.length - height);
  const start = Math.max(first, Math.min(cursor ?? tail, tail));
  return { start, tail, lines: lines.slice(start - first, start - first + height) };
}
