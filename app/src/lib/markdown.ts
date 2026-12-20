import DOMPurify from 'dompurify';
import { marked } from 'marked';

marked.setOptions({ gfm: true, breaks: true });

function sanitize(html: string): string {
  if (typeof window === 'undefined') return '';
  return DOMPurify.sanitize(html, { USE_PROFILES: { html: true } });
}

export function renderMarkdown(text: string): string {
  if (!text) return '';
  return sanitize(marked.parse(text, { async: false }) as string);
}

// Inline-only variant (bold, links, code spans) for fragments that must stay
// inside a clickable sentence span rather than becoming block elements.
export function renderMarkdownInline(text: string): string {
  if (!text) return '';
  return sanitize(marked.parseInline(text, { async: false }) as string);
}
