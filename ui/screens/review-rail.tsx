import { Text } from 'ink';
import stringWidth from 'string-width';
import type { Review } from '../domain/review.js';
import { liveWorkflow, type WorkflowStep } from '../domain/workflow.js';

const separator = ' │ ';
const dot = '● ';
const progressWidth = 4;

function countLabels(labels: string[]) {
  const counts = new Map<string, number>();
  for (const label of labels) counts.set(label, (counts.get(label) ?? 0) + 1);
  return counts;
}

function railLabels(reviews: readonly Review[]) {
  const counts = countLabels(reviews.map((review) => review.label));
  const attempts = new Map<string, number>();
  return reviews.map(({ label }) => {
    const attempt = (attempts.get(label) ?? 0) + 1;
    attempts.set(label, attempt);
    const suffix = (counts.get(label) ?? 0) > 1 ? ` (${attempt})` : '';
    return {
      full: label + suffix,
      short: (label.split('/').at(-1) ?? label) + suffix,
      number: (label.match(/#\d+$/)?.[0] ?? label) + suffix,
    };
  });
}

function railWindow(reviews: readonly Review[], index: number, columns: number) {
  const labels = railLabels(reviews);
  const shortCounts = countLabels(labels.map(({ short }) => short));
  const numberCounts = countLabels(labels.map(({ number }) => number));
  const short = labels.map((label) =>
    shortCounts.get(label.short) === 1 ? label.short : label.full,
  );
  const numbers = labels.map((label, i) =>
    numberCounts.get(label.number) === 1 ? label.number : short[i],
  );
  const minTabWidth = dot.length + 1 + 1 + progressWidth;
  const maxSize = Math.min(reviews.length, Math.floor((columns - 4) / minTabWidth));
  for (let size = maxSize; size > 0; size--) {
    const start = Math.max(0, Math.min(index - Math.floor(size / 2), reviews.length - size));
    const remaining = reviews.length - start - size;
    const before = start ? `+${start} ` : '';
    const after = remaining ? ` +${remaining}` : '';
    const overhead = 4 + (size - 1) * separator.length + before.length + after.length;
    for (const variant of [short, numbers]) {
      const tabs = variant.slice(start, start + size);
      const width = tabs.reduce(
        (sum, label) => sum + stringWidth(label) + minTabWidth - 1,
        overhead,
      );
      if (width <= columns) return { start, before, after, tabs };
    }
  }
  return { start: index, before: '', after: '', tabs: [] };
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
  const { start, before, after, tabs } = railWindow(reviews, index, columns);
  const fallback = reviews[index].label.match(/#\d+$/)?.[0] ?? reviews[index].label;
  return (
    <Text wrap="truncate-end">
      <Text dimColor={index === 0} color={index > 0 ? 'cyan' : undefined}>
        {'‹ '}
      </Text>
      <Text dimColor>{before}</Text>
      {tabs.length ? (
        tabs.map((label, offset) => {
          const review = reviews[start + offset];
          const selected = start + offset === index;
          const workflow = liveWorkflow(steps, review);
          const done = workflow.filter((step) => step.status === 'done').length;
          const percent =
            `${workflow.length ? Math.floor((100 * done) / workflow.length) : 0}%`.padStart(
              progressWidth,
            );
          return (
            <Text key={review.id}>
              {offset > 0 && <Text dimColor>{separator}</Text>}
              <Text
                bold={selected}
                backgroundColor={selected ? 'cyan' : undefined}
                color={selected ? '#08141a' : undefined}
              >
                <Text
                  color={
                    selected
                      ? '#08141a'
                      : review.status === 'running'
                        ? 'cyan'
                        : review.status === 'done'
                          ? 'green'
                          : 'red'
                  }
                  dimColor={!selected && review.status === 'interrupted'}
                >
                  {dot}
                </Text>
                {label} {percent}
              </Text>
            </Text>
          );
        })
      ) : (
        <Text bold color="cyan">
          {fallback}
        </Text>
      )}
      <Text dimColor>{after}</Text>
      <Text
        dimColor={index === reviews.length - 1}
        color={index < reviews.length - 1 ? 'cyan' : undefined}
      >
        {' ›'}
      </Text>
    </Text>
  );
}
