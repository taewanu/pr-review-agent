import { Text } from 'ink';
import type { ReactNode } from 'react';
import type { DiagramRow, DiagramSegment, DiagramTone } from '../domain/workflow-diagram.js';

export function segmentProps(tone?: DiagramTone, bold?: boolean) {
  switch (tone) {
    case 'done':
      return { color: 'green' as const, bold };
    case 'running':
      return { color: 'cyan' as const, bold };
    case 'failed':
      return { color: 'red' as const, bold };
    case 'inactive':
      return { color: '#808080' as const, bold };
    case 'muted':
      return { dimColor: true, bold };
    case 'header':
      return { color: 'cyan' as const, bold: bold ?? true };
    default:
      return { bold };
  }
}

function renderSegment(segment: DiagramSegment, index: number) {
  const props = segmentProps(segment.tone, segment.bold);
  return (
    <Text key={index} {...props}>
      {segment.text}
    </Text>
  );
}

export function diagramRows(rows: DiagramRow[]): ReactNode[] {
  return rows.map((row) => (
    <Text key={row.key} wrap="truncate-end">
      {row.segments.map(renderSegment)}
    </Text>
  ));
}
