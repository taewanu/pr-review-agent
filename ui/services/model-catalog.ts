import { parseModelCatalog, type CatalogModel } from '../domain/setup.js';
import { capture } from './backend.js';

type CatalogResult = { options: CatalogModel[] } | { error: string };

export async function listModels(harness: string, signal: AbortSignal): Promise<CatalogResult> {
  try {
    const result = await capture(
      'bin/setup-model.sh',
      ['--list-models', '--harness', harness],
      signal,
    );
    return result.code === 0
      ? { options: parseModelCatalog(result.output) }
      : { error: result.output };
  } catch (error) {
    return { error: (error as Error).message };
  }
}
