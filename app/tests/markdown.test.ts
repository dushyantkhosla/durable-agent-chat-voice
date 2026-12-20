// Behavior tests for renderMarkdown sanitizing, exercised through the real
// marked + DOMPurify path. DOMPurify only sanitizes with a real DOM, and the
// real render path must be proven inert, so this file is the deliberate
// exception that uses jsdom (loaded dynamically so pure-helper suites never
// depend on it).
// Run from the repo root (or app/): node --experimental-strip-types --test app/tests/markdown.test.ts
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';

// @ts-expect-error -- jsdom ships no bundled TypeScript types.
const { JSDOM } = await import('jsdom');

// renderMarkdown's DOMPurify module reads the global window when it is first
// imported, and renderMarkdown itself renders only when window exists.
const dom = new JSDOM('<!doctype html><html><body></body></html>');
(globalThis as unknown as { window: unknown }).window = dom.window;

const { renderMarkdown, renderMarkdownInline } = await import('../src/lib/markdown.ts');

function assertInert(html: string): void {
  const parsed = new JSDOM(`<!doctype html><html><body>${html}</body></html>`);
  const { document } = parsed.window;
  assert.equal(document.querySelector('script'), null, `script element survived: ${html}`);
  assert.equal(document.querySelector('iframe'), null, `iframe element survived: ${html}`);
  assert.equal(document.querySelector('object'), null, `object element survived: ${html}`);
  assert.equal(document.querySelector('embed'), null, `embed element survived: ${html}`);
  for (const element of document.body.querySelectorAll('*')) {
    for (const attribute of element.attributes) {
      const name = attribute.name.toLowerCase();
      const value = attribute.value.trim().toLowerCase().replace(/[\u0000-\u0020]+/g, '');
      assert.ok(!name.startsWith('on'), `event handler ${name} survived: ${html}`);
      if (name === 'href' || name === 'src' || name === 'xlink:href') {
        assert.ok(!value.startsWith('javascript:'), `javascript URL survived: ${html}`);
        assert.ok(!value.startsWith('data:text/html'), `data HTML URL survived: ${html}`);
      }
    }
  }
}

describe('renderMarkdown sanitizing', () => {
  it('still renders ordinary markdown while a DOM is available', () => {
    const html = renderMarkdown('**bold** and [link](https://example.com)');
    assert.match(html, /<strong>bold<\/strong>/);
    assert.match(html, /href="https:\/\/example\.com"/);
    assertInert(html);
  });

  it('strips script markup from markdown and raw HTML', () => {
    for (const input of [
      '<script>alert(1)</script>',
      'before <script>alert(1)</script> after',
      '<scr<script>ipt>alert(1)</script>',
      '<SCRIPT SRC="javascript:alert(1)"></SCRIPT>'
    ]) {
      assertInert(renderMarkdown(input));
    }
  });

  it('removes event-handler attributes from tags and malformed markup', () => {
    for (const input of [
      '<img src=x onerror=alert(1)>',
      '<svg onload=alert(1)></svg>',
      '<div onclick="alert(1)">hi</div>',
      '<img src=x onerror=alert(1)',
      '<a href="https://example.com" onmouseover="alert(1)">x</a>'
    ]) {
      assertInert(renderMarkdown(input));
    }
  });

  it('renders inline markdown for voice sentence pieces without block wrappers', () => {
    const html = renderMarkdownInline('**Season 1** — see [Wikipedia](https://example.com)');
    assert.match(html, /<strong>Season 1<\/strong>/);
    assert.match(html, /href="https:\/\/example\.com"/);
    assert.ok(!html.includes('<p>'), `inline render leaked a block wrapper: ${html}`);
    assertInert(renderMarkdownInline('**x** <script>alert(1)</script>'));
  });

  it('drops javascript: URLs from markdown links and raw anchors', () => {
    for (const input of [
      '[click](javascript:alert(1))',
      '[click](JaVaScRiPt:alert(1))',
      '<a href="javascript:alert(1)">x</a>',
      '[data](data:text/html,<script>alert(1)</script>)'
    ]) {
      assertInert(renderMarkdown(input));
    }
  });
});
