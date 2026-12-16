import { readdir } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createJiti } from 'jiti';
import type { Extension, Registry } from '@earendil-works/pi-durable';

const EXTENSION_FILE = /\.(ts|js|mjs)$/i;
const RUNTIME_MODULES = [
  '@earendil-works/pi-durable',
  '@earendil-works/pi-durable/tools',
  '@earendil-works/pi-durable/env/node',
  '@earendil-works/pi-durable/codemode',
  '@earendil-works/pi-codemode',
  '@earendil-works/chord/context',
  '@earendil-works/pi-schema',
  '@earendil-works/pi-ai',
  '@pydantic/monty',
  '@pydantic/monty/node'
];

/** Extensions live outside app/, so alias bare imports to the app's own installed copies. */
function runtimeAliases(): Record<string, string> {
  const aliases: Record<string, string> = {};
  for (const name of RUNTIME_MODULES) {
    try {
      aliases[name] = fileURLToPath(import.meta.resolve(name));
    } catch {
      // Optional module not installed.
    }
  }
  return aliases;
}

/**
 * Dynamic loader for /workspace/extensions/*.ts|js. Installs default exports
 * (an Extension or Extension[]) into the Pi Durable ExtensionRegistry. After
 * adding a module, reload_harness restarts the process so this runs again.
 */
export async function loadWorkspaceExtensions(
  registry: Registry,
  workspaceDir: string
): Promise<{ loaded: string[]; errors: string[] }> {
  const dir = join(workspaceDir, 'extensions');
  const names = await readdir(dir).catch(() => [] as string[]);
  const jiti = createJiti(import.meta.url, { moduleCache: false, alias: runtimeAliases() });
  const loaded: string[] = [];
  const errors: string[] = [];

  for (const file of names.filter((n) => EXTENSION_FILE.test(n) && !n.endsWith('.d.ts')).sort()) {
    try {
      const mod = await jiti.import<Record<string, unknown>>(join(dir, file));
      const exported = [mod.default, mod.extension, mod.extensions];
      const unique = [...new Set(exported.flatMap((v) => (Array.isArray(v) ? v : [v])).filter(isExtension))];
      if (!unique.length) throw new Error('no Extension export (default-export defineExtension(...) or an array)');
      for (const extension of unique) {
        registry.install(extension);
        loaded.push(`${file}:${extension.name}`);
      }
    } catch (error) {
      errors.push(`${file}: ${error instanceof Error ? error.message : String(error)}`);
    }
  }
  return { loaded, errors };
}

function isExtension(value: unknown): value is Extension {
  if (!value || typeof value !== 'object') return false;
  const candidate = value as Partial<Extension>;
  return (
    typeof candidate.name === 'string' &&
    (Array.isArray(candidate.tools) || Array.isArray(candidate.sections) ||
      Array.isArray(candidate.hooks) || Array.isArray(candidate.tasks))
  );
}
