/**
 * The cap on the keys a scan is sent is the AI service's, written a second
 * time on this side of the wire (D434).
 *
 * The generated client carries types and no limits, so nothing but this test
 * holds the two together. Raising one without the other is how a scan that
 * worked yesterday is refused whole today, for the length of a list.
 */

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

import { KNOWN_DEDUPE_KEYS_MAX } from '../src/db/queries/observations.js';

describe('the keys a scan is told it already stored', () => {
  it('are never more than the AI service accepts in one request', () => {
    const spec = JSON.parse(
      readFileSync(fileURLToPath(new URL('../../../services/ai/openapi.json', import.meta.url)), 'utf8'),
    ) as {
      components: { schemas: { PortfolioScanRequest: { properties: { known_dedupe_keys: { maxItems: number } } } } };
    };
    const accepted = spec.components.schemas.PortfolioScanRequest.properties.known_dedupe_keys.maxItems;
    expect(accepted).toBeGreaterThan(0);
    expect(KNOWN_DEDUPE_KEYS_MAX).toBe(accepted);
  });
});
