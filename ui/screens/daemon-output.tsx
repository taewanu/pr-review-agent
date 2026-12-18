import { Box, Text } from 'ink';
import { Panel } from '../components/primitives.js';
import type { LogBuffer } from '../domain/logs.js';

export function DaemonOutput({
  buffer,
  page,
  height,
  framed,
  status,
  following,
}: {
  buffer: LogBuffer;
  page: { start: number; lines: string[] };
  height: number;
  framed: boolean;
  status: string;
  following: boolean;
}) {
  const count = buffer.lines.length;
  const title = count
    ? `Daemon output · ${page.start - buffer.first + 1}–${page.start - buffer.first + page.lines.length}/${count} · ${following ? 'Following' : 'Paused'}`
    : 'Daemon output';
  const lines = page.lines.length ? page.lines : ['No daemon output yet.'];
  const body = lines.map((line, index) => (
    <Text key={page.start + index} dimColor={!count} wrap="truncate-end">
      {line || ' '}
    </Text>
  ));
  return (
    <Box flexDirection="column" height={height} overflow="hidden">
      <Text bold color="cyan" wrap="truncate-end">
        {status}
      </Text>
      {framed ? (
        <Panel title={title}>{body}</Panel>
      ) : (
        <>
          <Text bold color="cyan" wrap="truncate-end">
            {title}
          </Text>
          {body}
        </>
      )}
      <Text dimColor wrap="truncate-end">
        ↑↓ scroll · End follow · l/Esc back · q stop
      </Text>
    </Box>
  );
}
