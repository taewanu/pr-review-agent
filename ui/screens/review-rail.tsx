import { Box, Text } from 'ink';
import type { Review } from '../domain/review.js';
import { liveWorkflow, reviewStage, type WorkflowStep } from '../domain/workflow.js';

export function ReviewRail({
  reviews,
  index,
  columns,
  steps,
}: {
  reviews: readonly Review[];
  index: number;
  columns: number;
  steps: WorkflowStep[];
}) {
  if (reviews.length < 2 || columns < 5) return null;
  const hiddenLabel = (count: number) => (count ? `+${count}` : '');
  let count = Math.min(reviews.length, Math.max(1, Math.floor((columns - 3) / 15)));
  let start: number;
  let before: string;
  let after: string;
  let chipWidth: number;
  for (;;) {
    start = Math.max(0, Math.min(index - Math.floor(count / 2), reviews.length - count));
    before = hiddenLabel(start);
    after = hiddenLabel(reviews.length - start - count);
    const overhead = 3 + count + (before ? before.length + 1 : 0) + (after ? after.length + 1 : 0);
    chipWidth = Math.floor((columns - overhead) / count);
    if (chipWidth >= 14 || count === 1) break;
    count--;
  }
  if (chipWidth < 8) {
    before = '';
    after = '';
    chipWidth = columns - 4;
  }

  return (
    <Box columnGap={1} height={1} overflow="hidden">
      <Text dimColor={index === 0} color={index > 0 ? 'cyan' : undefined}>
        ←
      </Text>
      {before && <Text dimColor>{before}</Text>}
      {reviews.slice(start, start + count).map((review, offset) => {
        const selected = start + offset === index;
        const shortLabel = review.label.split('/').at(-1) ?? review.label;
        const label = chipWidth >= 32 ? review.label : shortLabel;
        let detail = '';
        if (chipWidth >= 22) detail = ` · ${reviewStage(review)}`;
        else if (review.status === 'running' && chipWidth >= shortLabel.length + 5) {
          const workflow = liveWorkflow(steps, review);
          const done = workflow.filter((step) => step.status === 'done').length;
          if (workflow.length) {
            const progress = ` ${Math.floor((100 * done) / workflow.length)}%`;
            if (2 + shortLabel.length + progress.length <= chipWidth) detail = progress;
          }
        }
        return (
          <Box key={review.label} width={chipWidth} flexShrink={0}>
            <Text
              bold={selected}
              backgroundColor={selected ? 'cyan' : undefined}
              color={selected ? 'black' : undefined}
              wrap="truncate-end"
            >
              {chipWidth >= 8 && (
                <Text
                  dimColor={!selected && review.status === 'interrupted'}
                  color={
                    selected
                      ? undefined
                      : review.status === 'running'
                        ? 'cyan'
                        : review.status === 'done'
                          ? 'green'
                          : 'red'
                  }
                >
                  ●{' '}
                </Text>
              )}
              {label}
              {detail}
            </Text>
          </Box>
        );
      })}
      {after && <Text dimColor>{after}</Text>}
      <Text
        dimColor={index === reviews.length - 1}
        color={index < reviews.length - 1 ? 'cyan' : undefined}
      >
        →
      </Text>
    </Box>
  );
}
