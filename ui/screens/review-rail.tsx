import { useMemo } from 'react';
import { Box, Text } from 'ink';
import stringWidth from 'string-width';
import type { Review } from '../domain/review.js';
import {
  buildWorkflowDiagram,
  downsampleDiagram,
  type DiagramTone,
  type ThumbnailCell,
} from '../domain/workflow-diagram.js';
import { liveWorkflow, type WorkflowStep } from '../domain/workflow.js';
import { segmentProps } from './workflow-diagram.js';

const imageWidth = 20;
const imageHeight = 5;
const cardWidth = imageWidth + 2;
export const reviewRailRows = imageHeight + 3;

function railWindow(count: number, index: number, columns: number) {
  const hidden = (n: number) => (n ? `+${n}` : '');
  for (let size = Math.min(count, Math.floor((columns - 4) / cardWidth)); size > 0; size--) {
    const start = Math.max(0, Math.min(index - Math.floor(size / 2), count - size));
    const before = hidden(start);
    const after = hidden(count - start - size);
    const overhead = 4 + (before ? before.length + 1 : 0) + (after ? after.length + 1 : 0);
    if (size * cardWidth + size - 1 + overhead <= columns) return { start, size, before, after };
  }
  return { start: index, size: 0, before: '', after: '' };
}

function attemptLabels(reviews: readonly Review[]): string[] {
  const counts = new Map<string, number>();
  const shortLabels = reviews.map((review) => review.label.split('/').at(-1) ?? review.label);
  for (const label of shortLabels) counts.set(label, (counts.get(label) ?? 0) + 1);
  const attempts = new Map<string, number>();
  return reviews.map(({ label }, index) => {
    const short = shortLabels[index];
    if (counts.get(short) === 1) return short;
    const peers = reviews.filter((review) => review.label === label).length;
    const attempt = (attempts.get(label) ?? 0) + 1;
    attempts.set(label, attempt);
    return peers === 1 ? label : `${short} (${attempt})`;
  });
}

function pixelColor(tone: DiagramTone | undefined) {
  if (!tone) return undefined;
  return segmentProps(tone).color ?? (tone === 'muted' ? '#414141' : '#b0b0b0');
}

function pixelCell({ upper, lower }: ThumbnailCell, index: number) {
  const top = pixelColor(upper);
  const bottom = pixelColor(lower);
  return (
    <Text key={index} color={top ?? bottom} backgroundColor={top ? bottom : undefined}>
      {top ? (top === bottom ? '█' : '▀') : bottom ? '▄' : ' '}
    </Text>
  );
}

function ReviewCard({
  review,
  label,
  selected,
  steps,
  publishDetail,
  showThumbnails,
}: {
  review: Review;
  label: string;
  selected: boolean;
  steps: WorkflowStep[];
  publishDetail: string;
  showThumbnails: boolean;
}) {
  const { image, percent } = useMemo(() => {
    const workflow = liveWorkflow(steps, review);
    const done = workflow.filter((step) => step.status === 'done').length;
    const percent = `${workflow.length ? Math.floor((100 * done) / workflow.length) : 0}%`.padStart(
      4,
    );
    const pictureTime = Math.max(
      review.ended ?? review.started,
      ...workflow.map(({ agent, phase }) => {
        const activity = agent ?? phase;
        return activity?.ended ?? activity?.started ?? review.started;
      }),
    );
    return {
      image: showThumbnails
        ? downsampleDiagram(
            buildWorkflowDiagram(workflow, 118, pictureTime, review.route, publishDetail),
            imageWidth,
            imageHeight,
          )
        : [],
      percent,
    };
  }, [steps, review, publishDetail, showThumbnails]);
  return (
    <Box
      width={cardWidth}
      height={showThumbnails ? reviewRailRows : 1}
      flexShrink={0}
      flexDirection="column"
      borderStyle={showThumbnails ? 'single' : undefined}
      borderColor={selected ? 'cyan' : '#626262'}
    >
      <Box>
        <Text
          color={review.status === 'running' ? 'cyan' : review.status === 'done' ? 'green' : 'red'}
          dimColor={review.status === 'interrupted'}
        >
          {'● '}
        </Text>
        <Box width={imageWidth - 7} flexShrink={0}>
          <Text bold={selected} wrap="truncate-middle">
            {label}
          </Text>
        </Box>
        <Text>{` ${percent}`}</Text>
      </Box>
      {image.map((row, index) => (
        <Text key={index} wrap="truncate-end">
          {row.map(pixelCell)}
        </Text>
      ))}
    </Box>
  );
}

export function ReviewRail({
  reviews,
  index,
  columns,
  steps,
  publishDetail,
  showThumbnails = true,
}: {
  reviews: readonly Review[];
  index: number;
  columns: number;
  steps: WorkflowStep[];
  publishDetail: string;
  showThumbnails?: boolean;
}) {
  if (reviews.length < 2 || columns < 5) return null;
  const { start, size, before, after } = railWindow(reviews.length, index, columns);
  const labels = attemptLabels(reviews);
  const fallback = reviews[index].label.match(/#\d+$/)?.[0] ?? labels[index];
  return (
    <Box height={showThumbnails ? reviewRailRows : 1} alignItems="center" overflow="hidden">
      <Text dimColor={index === 0} color={index > 0 ? 'cyan' : undefined}>
        {'‹ '}
      </Text>
      {before && <Text dimColor>{before} </Text>}
      {size ? (
        <Box gap={1} flexShrink={0}>
          {reviews.slice(start, start + size).map((review, offset) => (
            <ReviewCard
              key={review.id}
              review={review}
              label={labels[start + offset]}
              selected={start + offset === index}
              steps={steps}
              publishDetail={publishDetail}
              showThumbnails={showThumbnails}
            />
          ))}
        </Box>
      ) : (
        <Box width={Math.min(columns - 4, stringWidth(fallback))} flexShrink={0}>
          <Text color="cyan" bold wrap="truncate-end">
            {fallback}
          </Text>
        </Box>
      )}
      {after && <Text dimColor> {after}</Text>}
      <Text
        dimColor={index === reviews.length - 1}
        color={index < reviews.length - 1 ? 'cyan' : undefined}
      >
        {' ›'}
      </Text>
    </Box>
  );
}
