import type { Review } from './review.js';

export function latestPerPullRequest(reviews: readonly Review[]): Review[] {
  const byPR = new Map<string, Review>();
  for (const review of reviews) {
    const current = byPR.get(review.label);
    if (!current || review.status === 'running' || current.status !== 'running')
      byPR.set(review.label, review);
  }
  return [...byPR.values()];
}

export function reviewPage(
  reviews: readonly Review[],
  selectedLabel: string | undefined,
  capacity: number,
) {
  const index = Math.max(
    0,
    reviews.findIndex((review) => review.label === selectedLabel),
  );
  const start = Math.max(0, Math.min(index - Math.floor(capacity / 2), reviews.length - capacity));
  return { index, start, rows: reviews.slice(start, start + capacity) };
}

export function reportedTokens(review: Review): number | undefined {
  let total: number | undefined;
  for (const { tokens } of review.agents) {
    if (tokens !== undefined) total = (total ?? 0) + tokens;
  }
  return total;
}
