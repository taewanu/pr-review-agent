import { useCallback, useEffect, useRef, useState } from 'react';
import type { CatalogModel } from '../domain/setup.js';
import { listModels } from '../services/model-catalog.js';

type Request = { controller: AbortController; result: ReturnType<typeof listModels> };
type Catalog = { loading: boolean; options?: CatalogModel[] };

const catalogCLIs = ['codex', 'agy'];

export function useModelCatalogs() {
  const [catalogs, setCatalogs] = useState<Partial<Record<string, Catalog>>>({});
  const requests = useRef(new Map<string, Request>());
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
    return request;
  }, []);

  useEffect(() => {
    const active = requests.current;
    for (const harness of catalogCLIs) discover(harness);
    return () => {
      for (const { controller } of active.values()) controller.abort();
      active.clear();
    };
  }, [discover]);

  const models = catalogCLIs.flatMap((harness) =>
    (catalogs[harness]?.options ?? []).map((model) => ({
      label: `${harness}:${model.label}`,
      value: `${harness}:${model.value}`,
      hint: model.hint,
    })),
  );
  const status = catalogCLIs
    .map((cli) => {
      const catalog = catalogs[cli];
      const count = catalog?.options?.length;
      return `${cli} ${!catalog || catalog.loading ? '…' : count || 'unavailable'}`;
    })
    .join(' · ');
  return {
    discover,
    models,
    status,
    loading: Object.values(catalogs).some((catalog) => catalog?.loading),
  };
}
