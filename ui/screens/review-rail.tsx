import { Fragment } from 'react';
import { Box, Text } from 'ink';
import stringWidth from 'string-width';
import type { Review } from '../domain/review.js';
import {
  buildWorkflowMiniature,
  miniatureRows,
  miniatureWidth,
} from '../domain/workflow-diagram.js';
import { liveWorkflow, type WorkflowStep } from '../domain/workflow.js';
import { renderDiagramRows } from './workflow-diagram.js';

const separator = ' │ ';
const dot = '● ';
const selectedForeground = '#08141a';
const cardWidth = miniatureWidth + 2;
export const miniatureRailRows = miniatureRows + 3;

function workflowProgress(workflow: WorkflowStep[]) {
  const done = workflow.filter((step) => step.status === 'done').length;
  return `${workflow.length ? Math.floor((100 * done) / workflow.length) : 0}%`.padStart(4);
}

function statusColor(review: Review) {
  return review.status === 'running' ? 'cyan' : review.status === 'done' ? 'green' : 'red';
}

export function miniatureRail(
  reviews: readonly Review[],
  index: number,
  columns: number,
  steps: WorkflowStep[],
) {
  const labelCounts = countLabels(reviews.map(({ label }) => label));
  const shortLabels = reviews.map(({ label }) => label.split('/').at(-1) ?? label);
  const shortCounts = countLabels(shortLabels);
  for (
    let size = Math.min(reviews.length, Math.floor((columns - 4) / cardWidth));
    size > 0;
    size--
  ) {
    const start = Math.max(0, Math.min(index - Math.floor(size / 2), reviews.length - size));
    const end = start + size;
    const before = start ? `+${start} ` : '';
    const after = end < reviews.length ? ` +${reviews.length - end}` : '';
    if (size * cardWidth + size - 1 + 4 + before.length + after.length > columns) continue;
    const cards = reviews.slice(start, end).flatMap((review, offset) => {
      const workflow = liveWorkflow(steps, review);
      const rows = buildWorkflowMiniature(workflow);
      if (!rows) return [];
      const short = shortLabels[start + offset];
      const label = shortCounts.get(short) === 1 ? short : review.label;
      const suffix =
        (labelCounts.get(review.label) ?? 0) > 1
          ? ` (${reviews.slice(0, start + offset + 1).filter(({ label }) => label === review.label).length})`
          : '';
      return [{ review, rows, label: label + suffix, progress: workflowProgress(workflow) }];
    });
    if (cards.length === size) return { start, before, after, cards };
  }
}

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
    return {
      full: review.label + suffix,
      short: (review.label.split('/').at(-1) ?? review.label) + suffix,
      number: (review.label.match(/#\d+$/)?.[0] ?? review.label) + suffix,
      progress: workflowProgress(workflow),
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
      .map(({ full, short, number, progress }) => {
        const shortLabel = shortCounts.get(short) === 1 ? short : full;
        const prNumber = numberCounts.get(number) === 1 ? number : shortLabel;
        return [`${shortLabel} ${progress}`, `${prNumber} ${progress}`, prNumber];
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
  miniature,
}: {
  reviews: readonly Review[];
  index: number;
  columns: number;
  steps: WorkflowStep[];
  miniature?: ReturnType<typeof miniatureRail>;
}) {
  if (reviews.length < 2 || columns < 5) return null;
  const left = (
    <Text dimColor={index === 0} color={index > 0 ? 'cyan' : undefined}>
      {'← '}
    </Text>
  );
  const right = (
    <Text
      dimColor={index === reviews.length - 1}
      color={index < reviews.length - 1 ? 'cyan' : undefined}
    >
      {' →'}
    </Text>
  );
  if (miniature)
    return (
      <Box alignItems="center">
        {left}
        {miniature.before && <Text dimColor>{miniature.before}</Text>}
        <Box gap={1}>
          {miniature.cards.map(({ review, rows, label, progress }, offset) => {
            const selected = miniature.start + offset === index;
            return (
              <Box
                key={review.id}
                width={cardWidth}
                height={miniatureRailRows}
                flexShrink={0}
                flexDirection="column"
                borderStyle="single"
                borderColor={selected ? 'cyan' : '#626262'}
              >
                <Box>
                  <Text color={statusColor(review)} dimColor={review.status === 'interrupted'}>
                    {dot}
                  </Text>
                  <Box width={miniatureWidth - dot.length - 5} flexShrink={0}>
                    <Text bold={selected} wrap="truncate-middle">
                      {label}
                    </Text>
                  </Box>
                  <Text>{` ${progress}`}</Text>
                </Box>
                {renderDiagramRows(rows)}
              </Box>
            );
          })}
        </Box>
        {miniature.after && <Text dimColor>{miniature.after}</Text>}
        {right}
      </Box>
    );
  const { start, before, after, labels, truncateAt } = railWindow(reviews, index, columns, steps);
  return (
    <Box height={1} overflow="hidden">
      {left}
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
                    color={selected ? selectedForeground : statusColor(review)}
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
      {right}
    </Box>
  );
}
