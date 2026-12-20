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
  columns,
  selected,
  heading,
}: {
  pr: string;
  stage: string;
  time: string;
  tokens: string;
  columns: number;
  selected?: boolean;
  heading?: boolean;
}) {
  const compact = columns < 60;
  const stageWidth = compact ? 12 : 26;
  const timeWidth = compact ? 5 : 8;
  const tokenWidth = compact ? 7 : 9;
  const labelWidth = 8;
  const showStage = columns >= labelWidth + stageWidth + 1;
  const showTime = columns >= labelWidth + stageWidth + timeWidth + 2;
  const showTokens = columns >= labelWidth + stageWidth + timeWidth + tokenWidth + 3;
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
      {showStage && (
        <Box width={stageWidth} flexShrink={0}>
          <Text dimColor={heading} wrap="truncate-end">
            {stage}
          </Text>
        </Box>
      )}
      {showTime && (
        <Box width={timeWidth} flexShrink={0}>
          <Text dimColor={heading} wrap="truncate-end">
            {time}
          </Text>
        </Box>
      )}
      {showTokens && (
        <Box width={tokenWidth} flexShrink={0}>
          <Text dimColor={heading} wrap="truncate-end">
            {tokens}
          </Text>
        </Box>
      )}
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
  const rowColumns = columns - (full ? 4 : 0);
  const title = `Pull requests · ${start + 1}–${start + rows.length}/${reviews.length}`;
  const reviewRows = rows.map((review, offset) => (
    <ReviewColumns
      key={review.label}
      pr={review.label}
      stage={reviewStage(review)}
      time={`${elapsed(review, now)}s`}
      tokens={reportedTokens(review)?.toLocaleString() ?? '—'}
      columns={rowColumns}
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
          time={rowColumns < 60 ? 'Time' : 'Elapsed'}
          tokens="Tokens"
          columns={rowColumns}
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
