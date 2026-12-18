import { Box, Text } from 'ink';
import { Panel } from '../components/primitives.js';
import { reportedTokens, reviewPage } from '../domain/review-list.js';
import type { Review } from '../domain/review.js';
import { elapsed, reviewStage } from '../domain/workflow.js';

function ReviewColumns({
  pr,
  stage,
  time,
  tokens,
  compact,
  selected,
  heading,
}: {
  pr: string;
  stage: string;
  time: string;
  tokens: string;
  compact: boolean;
  selected?: boolean;
  heading?: boolean;
}) {
  return (
    <Box columnGap={1}>
      <Box flexGrow={1} flexBasis={0} minWidth={0}>
        <Text
          bold={heading || selected}
          color={selected ? 'cyan' : undefined}
          wrap="truncate-middle"
        >
          {selected ? '› ' : '  '}
          {pr}
        </Text>
      </Box>
      <Box width={compact ? 12 : 26} flexShrink={1} minWidth={0}>
        <Text dimColor={heading} wrap="truncate-end">
          {stage}
        </Text>
      </Box>
      <Box width={compact ? 5 : 8} flexShrink={1}>
        <Text dimColor={heading} wrap="truncate-end">
          {time}
        </Text>
      </Box>
      <Box width={compact ? 7 : 9} flexShrink={1}>
        <Text dimColor={heading} wrap="truncate-end">
          {tokens}
        </Text>
      </Box>
    </Box>
  );
}

export function ReviewList({
  reviews,
  selectedLabel,
  now,
  height,
  columns,
}: {
  reviews: Review[];
  selectedLabel?: string;
  now: number;
  height: number;
  columns: number;
}) {
  if (height === 0) return null;
  const full = height >= 7 && columns >= 32;
  const capacity = Math.max(1, height - (full ? 6 : 1));
  const { index, start, rows } = reviewPage(reviews, selectedLabel, capacity);
  const compact = columns < 64;
  const title = `Pull requests · ${start + 1}–${start + rows.length}/${reviews.length}`;
  const reviewRows = rows.map((review, offset) => (
    <ReviewColumns
      key={review.label}
      pr={review.label}
      stage={reviewStage(review)}
      time={`${elapsed(review, now)}s`}
      tokens={reportedTokens(review)?.toLocaleString() ?? '—'}
      compact={compact}
      selected={start + offset === index}
    />
  ));
  if (!full)
    return (
      <>
        <Text bold color="cyan" wrap="truncate-end">
          {title}
        </Text>
        {height > 1 && reviewRows}
      </>
    );
  const budgetStatusSlot = <Box height={1} />;
  return (
    <>
      {budgetStatusSlot}
      <Panel title={title}>
        <ReviewColumns
          pr="Pull request"
          stage="Stage"
          time={compact ? 'Time' : 'Elapsed'}
          tokens="Tokens"
          compact={compact}
          heading
        />
        {reviewRows}
        <Text dimColor wrap="truncate-end">
          ↑↓ select · Enter open workflow · l logs · q/Esc home · Ctrl+C quit
        </Text>
      </Panel>
    </>
  );
}
