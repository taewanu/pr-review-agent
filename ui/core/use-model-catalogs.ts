import { useCallback, useEffect, useRef, useState } from 'react';
import { harnesses, type CatalogModel } from '../domain/setup.js';
import { listModels } from '../services/model-catalog.js';

type Request = { controller: AbortController; result: ReturnType<typeof listModels> };
type Catalog = { loading: boolean; options?: CatalogModel[] };

export function useModelCatalogs(referencedHarnesses: readonly string[]) {
  const [catalogs, setCatalogs] = useState<Partial<Record<string, Catalog>>>({});
  const requests = useRef(new Map<string, Request>());
  const attempted = useRef(new Set<string>());
  const discover = useCallback((harness: string): Request => {
    const pending = requests.current.get(harness);
    if (pending) return pending;

    const controller = new AbortController();
    setCatalogs((previous) => ({
      ...previous,
      [harness]: { ...previous[harness], loading: true },
    }));
    const result = listModels(harness, controller.signal).then((result) => {
      if (requests.current.get(harness)?.controller !== controller) return result;
      requests.current.delete(harness);
      setCatalogs((previous) => ({
        ...previous,
        [harness]: {
          loading: false,
          options:
            !controller.signal.aborted && 'options' in result
              ? result.options
              : previous[harness]?.options,
        },
      }));
      return result;
    });
    const request = { controller, result };
    requests.current.set(harness, request);
    attempted.current.add(harness);
    return request;
  }, []);

  useEffect(
    () => () => {
      const pending = [...requests.current.values()];
      requests.current.clear();
      attempted.current.clear();
      for (const { controller } of pending) controller.abort();
    },
    [],
  );

  const needsCodex = referencedHarnesses.includes('codex');
  const needsAgy = referencedHarnesses.includes('agy');
  useEffect(() => {
    if (needsCodex && !attempted.current.has('codex')) discover('codex');
    if (needsAgy && !attempted.current.has('agy')) discover('agy');
  }, [discover, needsCodex, needsAgy]);

  const models = harnesses.flatMap((harness) =>
    (catalogs[harness]?.options ?? []).map((model) => ({
      label: `${harness}:${model.label}`,
      value: `${harness}:${model.value}`,
      hint: model.hint,
    })),
  );
  return { discover, models, loading: Object.values(catalogs).some((catalog) => catalog?.loading) };
}
