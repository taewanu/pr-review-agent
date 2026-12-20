import { useEffect, useState } from 'react';

export function useFrame(frameCount: number, intervalMs: number, enabled = true): number {
  const [frame, setFrame] = useState(0);
  useEffect(() => {
    if (!enabled || frameCount <= 1 || intervalMs <= 0) return;
    const timer = setInterval(() => {
      setFrame((current) => (current + 1) % frameCount);
    }, intervalMs);
    return () => clearInterval(timer);
  }, [enabled, frameCount, intervalMs]);
  return frame % Math.max(1, frameCount);
}
