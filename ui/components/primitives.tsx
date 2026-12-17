import { useCallback, useState, useSyncExternalStore, type ReactNode } from 'react';
import { Box, Text, useInput, useStdout } from 'ink';

export function useTerminalSize() {
  const { stdout } = useStdout();
  const subscribe = useCallback(
    (notify: () => void) => {
      stdout.on('resize', notify);
      return () => {
        stdout.off('resize', notify);
      };
    },
    [stdout],
  );
  const columns = useSyncExternalStore(subscribe, () => stdout.columns || 80);
  const rows = useSyncExternalStore(subscribe, () => stdout.rows || 24);
  return { columns, rows };
}

export function Panel({ title, children }: { title: string; children: ReactNode }) {
  return (
    <Box flexDirection="column" borderStyle="round" borderColor="gray" paddingX={1}>
      <Text bold color="cyan" wrap="truncate-end">
        {title}
      </Text>
      {children}
    </Box>
  );
}

export function Menu<Value extends string>({
  items,
  onSelect,
  initial = 0,
}: {
  items: readonly { label: string; value: Value; hint?: string; section?: string }[];
  onSelect: (value: NoInfer<Value>) => void;
  initial?: number;
}) {
  const [selected, setSelected] = useState(Math.max(0, Math.min(initial, items.length - 1)));
  const { rows } = useTerminalSize();
  const visibleCount = Math.max(3, rows - 14);
  let start = Math.max(
    0,
    Math.min(selected - Math.floor(visibleCount / 2), items.length - visibleCount),
  );
  let end = Math.min(items.length, start + visibleCount);
  const rowCount = () =>
    items
      .slice(start, end)
      .reduce(
        (count, item, i, visible) =>
          count +
          1 +
          (item.section && (i === 0 || item.section !== visible[i - 1]?.section) ? 1 : 0),
        0,
      );
  while (rowCount() > visibleCount) {
    if (end - 1 > selected) end--;
    else start++;
  }
  useInput((input, key) => {
    if (key.upArrow) setSelected((i) => (i - 1 + items.length) % items.length);
    if (key.downArrow) setSelected((i) => (i + 1) % items.length);
    if (key.return && items[selected]) onSelect(items[selected].value);
  });
  return (
    <Box flexDirection="column" marginY={1}>
      {start > 0 && <Text dimColor> ↑ {start} more</Text>}
      {items.slice(start, end).map((item, offset) => {
        const i = start + offset;
        return (
          <Box key={item.value} flexDirection="column">
            {item.section && (offset === 0 || item.section !== items[i - 1]?.section) && (
              <Text bold color="cyan" wrap="truncate-end">
                {item.section}
              </Text>
            )}
            <Text color={i === selected ? 'cyan' : undefined} wrap="truncate-end">
              {i === selected ? '› ' : '  '}
              {item.label}
            </Text>
          </Box>
        );
      })}
      {end < items.length && <Text dimColor> ↓ {items.length - end} more</Text>}
      {items[selected]?.hint && (
        <Text dimColor wrap="truncate-end">
          {items[selected]?.hint}
        </Text>
      )}
    </Box>
  );
}

export function Field({
  label,
  value,
  onSubmit,
}: {
  label: string;
  value: string;
  onSubmit: (value: string) => void;
}) {
  const [text, setText] = useState(value);
  useInput((input, key) => {
    if (key.return) return onSubmit(text.trim());
    if (key.backspace || key.delete) return setText((s) => Array.from(s).slice(0, -1).join(''));
    if (key.ctrl && input === 'u') return setText('');
    if (
      !key.ctrl &&
      !key.meta &&
      !key.escape &&
      !key.upArrow &&
      !key.downArrow &&
      !key.leftArrow &&
      !key.rightArrow
    )
      setText((s) => (s + input.replace(/[\x00-\x1f\x7f-\x9f]/g, '')).slice(0, 2000));
  });
  return (
    <Box flexDirection="column" marginY={1}>
      <Text bold>{label}</Text>
      <Text color="cyan" wrap="truncate-start">
        › {text}
        <Text inverse> </Text>
      </Text>
      <Text dimColor>Enter accept · Ctrl+U clear · Esc back</Text>
    </Box>
  );
}
