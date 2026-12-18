// No-dependency tests for artifact serving helpers and route boundaries.
// Run from the repo root: node --experimental-strip-types --test app/tests/artifacts.test.ts
import { after, before, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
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
});
