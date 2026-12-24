import { expect, it } from 'vitest';
import { duration } from '../../src/duration';

it('writes seconds the way people say them', () => {
  expect(duration(86400)).toBe('1 day');
  expect(duration(5400)).toBe('1 hour 30 minutes');
  expect(duration(604800)).toBe('7 days');
  expect(duration(61)).toBe('1 minute 1 second');
  expect(duration(Number(''))).toBe('not set');
});
