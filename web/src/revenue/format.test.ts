import { describe, expect, it } from 'vitest';
import { minorAmount, money } from './format';

describe('Revenue amounts', () => {
  it('preserves exact two-decimal amounts without floating-point rounding', () => {
    expect(minorAmount('2000')).toBe(200000);
    expect(minorAmount('19.99')).toBe(1999);
    expect(minorAmount('0.29')).toBe(29);
    expect(minorAmount('2.5')).toBe(250);
    expect(minorAmount('0')).toBe(0);
    expect(money(200000, 'INR')).toBe('₹2,000.00');
  });

  it.each(['-1', '1e3', '2.001', '1,000', 'Infinity', '', 'NaN', '01.2'])(
    'refuses an ambiguous or lossy amount: %s',
    value => {
      expect(() => minorAmount(value)).toThrow();
    }
  );
});
