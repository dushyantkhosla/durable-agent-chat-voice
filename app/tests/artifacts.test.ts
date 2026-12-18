// No-dependency tests for artifact serving helpers and route boundaries.
// Run from the repo root: node --experimental-strip-types --test app/tests/artifacts.test.ts
import { after, before, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { mkdir, mkdtemp, open, realpath, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { registerHooks } from 'node:module';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

type ArtifactsModule = typeof import('../src/lib/server/artifacts.ts');
type RouteModule = {
  GET: (event: { params: { path: string }; url: URL }) => Promise<Response>;
};

let workspaceDir: string;
let artifactsDir: string;
let artifacts: ArtifactsModule;
let route: RouteModule;

before(async () => {
  workspaceDir = await mkdtemp(join(tmpdir(), 'artifacts-test-'));
  artifactsDir = join(workspaceDir, 'artifacts');
  await mkdir(artifactsDir, { recursive: true });
  process.env.WORKSPACE_DIR = workspaceDir;
  artifacts = await import('../src/lib/server/artifacts.ts');
  // Mirror SvelteKit's `$lib` alias so the real route module loads under plain Node.
  registerHooks({
    resolve(specifier, context, nextResolve) {
      if (specifier.startsWith('$lib/')) {
        const target = join(import.meta.dirname, '../src/lib', `${specifier.slice('$lib/'.length)}.ts`);
        return nextResolve(pathToFileURL(target).href, context);
      }
      return nextResolve(specifier, context);
    }
  });
  const routeUrl = pathToFileURL(
    join(import.meta.dirname, '../src/routes/api/artifacts/[...path]/+server.ts')
  ).href;
  route = await import(routeUrl);
});

after(async () => {
  await rm(workspaceDir, { recursive: true, force: true });
});

async function writeArtifact(relativePath: string, data: string | Uint8Array): Promise<void> {
  const target = join(artifactsDir, relativePath);
  await mkdir(join(target, '..'), { recursive: true });
  await writeFile(target, data);
}

function artifactRequest(relativePath: string, query = ''): { params: { path: string }; url: URL } {
  return {
    params: { path: relativePath },
    url: new URL(`http://localhost/api/artifacts/${relativePath}${query}`)
  };
}

describe('artifactResponseHeaders', () => {
  it('forces HTML artifacts to download even when inline is requested', () => {
    const headers = artifacts.artifactResponseHeaders({
      filename: 'report.html',
      size: 123,
      inline: true
    });
    assert.equal(headers['content-type'], 'text/html; charset=utf-8');
    assert.equal(headers['content-length'], '123');
    assert.equal(headers['content-disposition'], 'attachment; filename="report.html"');
    assert.equal(headers['x-content-type-options'], 'nosniff');
    assert.match(headers['content-security-policy'], /sandbox/);
    assert.match(headers['content-security-policy'], /default-src 'none'/);
  });

  it('forces SVG and .htm artifacts to download when inline is requested', () => {
    for (const [filename, contentType] of [
      ['chart.svg', 'image/svg+xml'],
      ['page.htm', 'text/html; charset=utf-8']
    ] as const) {
      const headers = artifacts.artifactResponseHeaders({ filename, size: 10, inline: true });
      assert.equal(headers['content-type'], contentType);
      assert.equal(headers['content-disposition'], `attachment; filename="${filename}"`);
    }
  });

  it('keeps PDFs and images inline when requested', () => {
    for (const [filename, contentType] of [
      ['manual.pdf', 'application/pdf'],
      ['photo.png', 'image/png'],
      ['photo.jpeg', 'image/jpeg'],
      ['photo.webp', 'image/webp']
    ] as const) {
      const headers = artifacts.artifactResponseHeaders({ filename, size: 42, inline: true });
      assert.equal(headers['content-type'], contentType);
      assert.equal(headers['content-disposition'], `inline; filename="${filename}"`);
    }
  });

  it('downloads PDFs and images by default without inline=1', () => {
    const headers = artifacts.artifactResponseHeaders({
      filename: 'manual.pdf',
      size: 42,
      inline: false
    });
    assert.equal(headers['content-disposition'], 'attachment; filename="manual.pdf"');
  });

  it('downloads other files with their content type and sanitized filename', () => {
    const headers = artifacts.artifactResponseHeaders({
      filename: 'archive.zip',
      size: 7,
      inline: false
    });
    assert.equal(headers['content-type'], 'application/zip');
    assert.equal(headers['content-disposition'], 'attachment; filename="archive.zip"');

    const unknown = artifacts.artifactResponseHeaders({
      filename: 'weird.bin',
      size: 3,
      inline: false
    });
    assert.equal(unknown['content-type'], 'application/octet-stream');

    const quoted = artifacts.artifactResponseHeaders({
      filename: 'a"b.txt',
      size: 1,
      inline: false
    });
    assert.equal(quoted['content-disposition'], 'attachment; filename="ab.txt"');
  });
});

describe('artifact route headers by type', () => {
  it('serves HTML inline request as an attachment with the HTML content type', async () => {
    await writeArtifact('report.html', '<script>alert(1)</script>');
    const response = await route.GET(artifactRequest('report.html', '?inline=1'));
    assert.equal(response.status, 200);
    assert.equal(response.headers.get('content-type'), 'text/html; charset=utf-8');
    assert.equal(response.headers.get('content-disposition'), 'attachment; filename="report.html"');
    assert.equal(response.headers.get('x-content-type-options'), 'nosniff');
    assert.match(response.headers.get('content-security-policy') ?? '', /sandbox/);
    assert.equal(await response.text(), '<script>alert(1)</script>');
  });

  it('serves SVG inline request as an attachment', async () => {
    await writeArtifact('chart.svg', '<svg xmlns="http://www.w3.org/2000/svg"></svg>');
    const response = await route.GET(artifactRequest('chart.svg', '?inline=1'));
    assert.equal(response.status, 200);
    assert.equal(response.headers.get('content-type'), 'image/svg+xml');
    assert.equal(response.headers.get('content-disposition'), 'attachment; filename="chart.svg"');
  });

  it('keeps PDF preview inline when requested', async () => {
    await writeArtifact('manual.pdf', '%PDF-1.4\n');
    const response = await route.GET(artifactRequest('manual.pdf', '?inline=1'));
    assert.equal(response.status, 200);
    assert.equal(response.headers.get('content-type'), 'application/pdf');
    assert.equal(response.headers.get('content-disposition'), 'inline; filename="manual.pdf"');
    assert.equal(await response.text(), '%PDF-1.4\n');
  });

  it('downloads non-preview files with the right name and type', async () => {
    await writeArtifact('archive.zip', new Uint8Array([0x50, 0x4b, 0x03, 0x04]));
    const response = await route.GET(artifactRequest('archive.zip'));
    assert.equal(response.status, 200);
    assert.equal(response.headers.get('content-type'), 'application/zip');
    assert.equal(response.headers.get('content-disposition'), 'attachment; filename="archive.zip"');
    assert.equal(response.headers.get('content-length'), '4');
    assert.deepEqual(new Uint8Array(await response.arrayBuffer()), new Uint8Array([0x50, 0x4b, 0x03, 0x04]));
  });

  it('streams a large artifact with content-length from stat without buffering it', async () => {
    const size = 32 * 1024 * 1024;
    const handle = await open(join(artifactsDir, 'large.bin'), 'w');
    await handle.truncate(size);
    await handle.close();

    const before = process.memoryUsage().arrayBuffers;
    const response = await route.GET(artifactRequest('large.bin'));
    const buffered = process.memoryUsage().arrayBuffers - before;

    assert.equal(response.status, 200);
    assert.equal(response.headers.get('content-length'), String(size));
    assert.equal(response.headers.get('content-type'), 'application/octet-stream');
    assert.ok(response.body instanceof ReadableStream);
    assert.ok(
      buffered < 8 * 1024 * 1024,
      `route returned after buffering ${buffered} bytes of a ${size}-byte file`
    );

    const reader = response.body.getReader();
    const first = await reader.read();
    assert.equal(first.done, false);
    assert.ok((first.value?.byteLength ?? 0) > 0);
    await reader.cancel();
  });

  it('rejects artifacts above the size cap with 413', async () => {
    const handle = await open(join(artifactsDir, 'huge.bin'), 'w');
    await handle.truncate(artifacts.MAX_ARTIFACT_BYTES + 1);
    await handle.close();

    const response = await route.GET(artifactRequest('huge.bin'));
    assert.equal(response.status, 413);
    assert.match(await response.text(), /too large/i);
  });

  it('rejects traversal and symlink escape attempts', async () => {
    await writeFile(join(workspaceDir, 'secret.txt'), 'outside secret');
    const traversal = await route.GET(artifactRequest('../secret.txt'));
    assert.equal(traversal.status, 400);
    assert.doesNotMatch(await traversal.text(), /outside secret/);

    await symlink(join(workspaceDir, 'secret.txt'), join(artifactsDir, 'leak.txt'));
    const escaped = await route.GET(artifactRequest('leak.txt'));
    assert.equal(escaped.status, 400);
    assert.doesNotMatch(await escaped.text(), /outside secret/);

    await symlink(workspaceDir, join(artifactsDir, 'outside-dir'));
    const dirEscape = await route.GET(artifactRequest('outside-dir/secret.txt'));
    assert.equal(dirEscape.status, 400);
    assert.doesNotMatch(await dirEscape.text(), /outside secret/);

    const missing = await route.GET(artifactRequest('does-not-exist.txt'));
    assert.equal(missing.status, 404);
  });
});

describe('artifact size cap', () => {
  it('allows files up to the cap and rejects anything above it', () => {
    assert.equal(artifacts.MAX_ARTIFACT_BYTES, 100 * 1024 * 1024);
    assert.equal(artifacts.exceedsArtifactSizeCap(0), false);
    assert.equal(artifacts.exceedsArtifactSizeCap(artifacts.MAX_ARTIFACT_BYTES), false);
    assert.equal(artifacts.exceedsArtifactSizeCap(artifacts.MAX_ARTIFACT_BYTES + 1), true);
  });
});

describe('artifact path confinement', () => {
  it('keeps the lexical `..` traversal rejection', () => {
    assert.equal(artifacts.resolveArtifactPath('../secret.txt', artifactsDir), undefined);
    assert.equal(artifacts.resolveArtifactPath('sub/../../secret.txt', artifactsDir), undefined);
    assert.equal(artifacts.resolveArtifactPath('/etc/passwd', artifactsDir), undefined);
    assert.equal(
      artifacts.resolveArtifactPath('sub/report.txt', artifactsDir),
      resolve(artifactsDir, 'sub/report.txt')
    );
  });

  it('resolves real paths inside the artifacts directory', async () => {
    await writeArtifact('inner.txt', 'inside');
    const resolved = await artifacts.resolveRealArtifactPath('inner.txt', artifactsDir);
    assert.equal(resolved, await realpath(join(artifactsDir, 'inner.txt')));
  });

  it('rejects traversal and symlinks that escape the artifacts directory', async () => {
    await writeFile(join(workspaceDir, 'outside.txt'), 'outside');
    await writeArtifact('inner-escape.txt', 'inside');
    await symlink(join(workspaceDir, 'outside.txt'), join(artifactsDir, 'escape-link.txt'));
    await symlink(workspaceDir, join(artifactsDir, 'escape-dir'));

    assert.equal(await artifacts.resolveRealArtifactPath('../outside.txt', artifactsDir), undefined);
    assert.equal(await artifacts.resolveRealArtifactPath('escape-link.txt', artifactsDir), undefined);
    assert.equal(
      await artifacts.resolveRealArtifactPath('escape-dir/outside.txt', artifactsDir),
      undefined
    );
  });

  it('allows symlinks that stay inside the artifacts directory', async () => {
    await writeArtifact('real-inside.txt', 'inside');
    await symlink(join(artifactsDir, 'real-inside.txt'), join(artifactsDir, 'alias-inside.txt'));
    const resolved = await artifacts.resolveRealArtifactPath('alias-inside.txt', artifactsDir);
    assert.equal(resolved, await realpath(join(artifactsDir, 'real-inside.txt')));
  });
});

describe('listArtifacts', () => {
  it('lists files in the artifacts directory unchanged', async () => {
    await writeArtifact('nested/listed.txt', 'hello');
    const items = await artifacts.listArtifacts();
    const listed = items.find((item) => item.path === 'nested/listed.txt');
    assert.ok(listed);
    assert.equal(listed.name, 'listed.txt');
    assert.equal(listed.size, 5);
    assert.equal(items.some((item) => item.name.startsWith('.')), false);
  });
});
