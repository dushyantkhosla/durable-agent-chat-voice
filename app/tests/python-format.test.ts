// No-dependency test for the pure Monty result-formatting helpers.
// Run from app/: node --experimental-strip-types --test tests/python-format.test.ts
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { formatMontyError, formatPythonValue } from '../src/lib/server/agent/python-format.ts';

describe('formatPythonValue', () => {
  it('renders scalars directly and None (null/undefined) as empty', () => {
    assert.equal(formatPythonValue(undefined), '');
    assert.equal(formatPythonValue(null), '');
    assert.equal(formatPythonValue(42), '42');
    assert.equal(formatPythonValue(2.5), '2.5');
    assert.equal(formatPythonValue(true), 'true');
    assert.equal(formatPythonValue('hello'), 'hello');
    assert.equal(formatPythonValue(10n), '10');
  });

  it('converts Monty containers (Map/Set/Array/BigInt) to JSON text', () => {
    const dict = new Map<string, unknown>([
      ['a', 1],
      ['b', new Set([1, 2])],
      ['c', [10n, new Map([['x', true]])]],
      ['d', { __monty_type__: 'Complex', real: 1, imag: 2 }]
    ]);
    assert.equal(
      formatPythonValue(dict),
      '{"a":1,"b":[1,2],"c":["10",{"x":true}],"d":{"__monty_type__":"Complex","real":1,"imag":2}}'
    );
  });

  it('decodes bytes as UTF-8 when possible, else reports the size', () => {
    assert.equal(formatPythonValue(Buffer.from('héllo')), 'héllo');
    assert.equal(formatPythonValue(Uint8Array.from([0xff, 0xfe, 0x00])), '[3 bytes]');
  });

  it('does not loop on cyclic structures', () => {
    const list: unknown[] = [1];
    list.push(list);
    assert.equal(formatPythonValue(list), '[1,"[circular]"]');
  });
});

describe('formatMontyError', () => {
  it('prefers the traceback display when available', () => {
    const error = {
      message: 'short',
      display: (format: string) => (format === 'traceback' ? 'Traceback...\nValueError: bad' : 'ValueError: bad')
    };
    assert.equal(formatMontyError(error), 'Traceback...\nValueError: bad');
  });

  it('falls back to Error.message and then String()', () => {
    assert.equal(formatMontyError(new Error('boom')), 'boom');
    assert.equal(formatMontyError({ display: () => { throw new Error('no'); }, message: 'short' }), '[object Object]');
    assert.equal(formatMontyError('plain'), 'plain');
  });
});
