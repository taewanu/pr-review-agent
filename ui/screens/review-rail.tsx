import { Fragment } from 'react';
import { Box, Text } from 'ink';
import stringWidth from 'string-width';
import type { Review } from '../domain/review.js';
import { liveWorkflow, reviewStage, type WorkflowStep } from '../domain/workflow.js';

const separator = ' │ ';
const dot = '● ';
const selectedForeground = '#08141a';

function countLabels(labels: string[]): Map<string, number> {
  const counts = new Map<string, number>();
  for (const label of labels) counts.set(label, (counts.get(label) ?? 0) + 1);
  return counts;
}

function railWindow(
  reviews: readonly Review[],
  index: number,
  columns: number,
  steps: WorkflowStep[],
) {
  const labelCounts = countLabels(reviews.map((review) => review.label));
  const attemptNumbers = new Map<string, number>();
  const details = reviews.map((review) => {
    const attempt = (attemptNumbers.get(review.label) ?? 0) + 1;
    attemptNumbers.set(review.label, attempt);
    const suffix = (labelCounts.get(review.label) ?? 0) > 1 ? ` (${attempt})` : '';
    const workflow = liveWorkflow(steps, review);
    const done = workflow.filter((step) => step.status === 'done').length;
    return {
      full: review.label + suffix,
      short: (review.label.split('/').at(-1) ?? review.label) + suffix,
      number: (review.label.match(/#\d+$/)?.[0] ?? review.label) + suffix,
      stage: reviewStage(review),
      progress: workflow.length ? `${Math.floor((100 * done) / workflow.length)}%` : '',
    };
  });
  const shortCounts = countLabels(details.map((detail) => detail.short));
  const numberCounts = countLabels(details.map((detail) => detail.number));
  const hiddenLabel = (n: number) => (n ? `+${n}` : '');
  const maxChips = Math.min(reviews.length, Math.max(1, Math.floor((columns - 3) / 15)));
  for (let count = maxChips; count > 0; count--) {
    const start = Math.max(0, Math.min(index - Math.floor(count / 2), reviews.length - count));
    const before = hiddenLabel(start);
    const after = hiddenLabel(reviews.length - start - count);
    const overhead =
      4 +
      (count - 1) * stringWidth(separator) +
      (before ? before.length + 1 : 0) +
      (after ? after.length + 1 : 0);
    const variants = details
      .slice(start, start + count)
      .map(({ full, short, number, stage, progress }) => {
        const shortLabel = shortCounts.get(short) === 1 ? short : full;
        const prNumber = numberCounts.get(number) === 1 ? number : shortLabel;
        const stageAndProgress = [stage, progress].filter(Boolean).join(' · ');
        const percent = progress ? ` ${progress}` : '';
        return [
          `${full} · ${stageAndProgress}`,
          `${shortLabel} · ${stageAndProgress}`,
          shortLabel + percent,
          prNumber + percent,
          prNumber,
        ];
      });
    for (let variant = 0; variant < variants[0].length; variant++) {
      const labels = variants.map((options) => options[variant]);
      if (labels.reduce((width, label) => width + stringWidth(dot + label), overhead) <= columns)
        return { start, before, after, labels, truncateAt: undefined };
    }
  }
  const detail = details[index];
  const label = numberCounts.get(detail.number) === 1 ? detail.number : detail.short;
  return { start: index, before: '', after: '', labels: [label], truncateAt: columns - 4 };
}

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
  const { start, before, after, labels, truncateAt } = railWindow(reviews, index, columns, steps);
  return (
    <Box height={1} overflow="hidden">
      <Text dimColor={index === 0} color={index > 0 ? 'cyan' : undefined}>
        {'← '}
      </Text>
      {before && <Text dimColor>{before} </Text>}
      {labels.map((label, offset) => {
        const review = reviews[start + offset];
        const selected = start + offset === index;
        return (
          <Fragment key={review.id}>
            {offset > 0 && <Text dimColor>{separator}</Text>}
            <Box width={truncateAt} flexShrink={0}>
              <Text
                bold={selected}
                backgroundColor={selected ? 'cyan' : undefined}
                color={selected ? selectedForeground : undefined}
                wrap="truncate-end"
              >
                {truncateAt === undefined && (
                  <Text
                    dimColor={!selected && review.status === 'interrupted'}
                    color={
                      selected
                        ? selectedForeground
                        : review.status === 'running'
                          ? 'cyan'
                          : review.status === 'done'
                            ? 'green'
                            : 'red'
                    }
                  >
                    {dot}
                  </Text>
                )}
                {label}
              </Text>
            </Box>
          </Fragment>
        );
      })}
      {after && <Text dimColor> {after}</Text>}
      <Text
        dimColor={index === reviews.length - 1}
        color={index < reviews.length - 1 ? 'cyan' : undefined}
      >
        {' →'}
      </Text>
    </Box>
  );
}
