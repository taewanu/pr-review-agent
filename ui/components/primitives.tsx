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

export function Panel({
  title,
  borderColor = 'gray',
  titleColor = 'cyan',
  children,
}: {
  title: string;
  borderColor?: string;
  titleColor?: string;
  children: ReactNode;
}) {
  return (
    <Box flexDirection="column" borderStyle="round" borderColor={borderColor} paddingX={1}>
      <Text bold color={titleColor} wrap="truncate-end">
        {title}
      </Text>
      {children}
    </Box>
  );
}

export type BadgeColor = 'cyan' | 'green' | 'yellow' | 'gray' | 'magenta' | 'red';

export type MenuItem<Value extends string> = {
  label: string;
  value: Value;
  hint?: string;
  section?: string;
  detail?: string;
  badge?: string;
  badgeColor?: BadgeColor;
  current?: boolean;
};

export function Menu<Value extends string>({
  items,
  onSelect,
  onCycle,
  onHighlight,
  initial = 0,
  reservedRows = 14,
  renderFooter,
}: {
  items: readonly MenuItem<Value>[];
  onSelect: (value: NoInfer<Value>) => void;
  onCycle?: (value: NoInfer<Value>, delta: -1 | 1) => void;
  onHighlight?: (value: NoInfer<Value>) => void;
  initial?: number;
  reservedRows?: number;
  renderFooter?: (item: MenuItem<Value>) => ReactNode;
}) {
  const [selected, setSelected] = useState(() => items[initial]?.value);
  const clamped = Math.max(
    0,
    items.findIndex((item) => item.value === selected),
  );
  const { rows } = useTerminalSize();
  const visibleCount = Math.max(3, rows - reservedRows);
  let start = Math.max(
    0,
    Math.min(clamped - Math.floor(visibleCount / 2), items.length - visibleCount),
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
    if (end - 1 > clamped) end--;
    else start++;
  }
  useInput((input, key) => {
    if ((key.upArrow || key.downArrow) && items.length) {
      const next = (clamped + (key.upArrow ? -1 : 1) + items.length) % items.length;
      setSelected(items[next].value);
      onHighlight?.(items[next].value);
    }
    if (key.leftArrow && onCycle && items[clamped]) onCycle(items[clamped].value, -1);
    if (key.rightArrow && onCycle && items[clamped]) onCycle(items[clamped].value, 1);
    if (key.return && items[clamped]) onSelect(items[clamped].value);
  });
  const active = items[clamped];
  return (
    <Box flexDirection="column" marginY={1}>
      {start > 0 && <Text dimColor> ↑ {start} more</Text>}
      {items.slice(start, end).map((item, offset) => {
        const i = start + offset;
        const isSelected = i === clamped;
        const suffix = [
          item.detail ? ` ${item.detail}` : '',
          item.current ? '  ✓ current' : '',
          item.badge ? `  [${item.badge}]` : '',
        ].join('');
        return (
          <Box key={item.value} flexDirection="column">
            {item.section && (offset === 0 || item.section !== items[i - 1]?.section) && (
              <Text bold dimColor wrap="truncate-end">
                ── {item.section} ──
              </Text>
            )}
            {isSelected ? (
              <Text bold inverse color="cyan" wrap="truncate-end">
                {'› '}
                {item.label}
                {suffix}{' '}
              </Text>
            ) : (
              <Text wrap="truncate-end">
                {'  '}
                {item.label}
                {item.detail && <Text dimColor> {item.detail}</Text>}
                {item.current && (
                  <Text bold color="green">
                    {'  ✓ current'}
                  </Text>
                )}
                {item.badge && (
                  <Text
                    color={item.badgeColor === 'gray' ? undefined : item.badgeColor}
                    dimColor={!item.badgeColor || item.badgeColor === 'gray'}
                  >
                    {`  [${item.badge}]`}
                  </Text>
                )}
              </Text>
            )}
          </Box>
        );
      })}
      {end < items.length && <Text dimColor> ↓ {items.length - end} more</Text>}
      {active &&
        (renderFooter ? (
          renderFooter(active)
        ) : active.hint ? (
          <Text dimColor wrap="truncate-end">
            {active.hint}
          </Text>
        ) : null)}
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
