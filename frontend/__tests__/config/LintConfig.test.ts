import { ESLint } from 'eslint';
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

describe('frontend lint gate', () => {
  it('uses the supported ESLint major and keeps core Next and React rules active', async () => {
    expect(Number(ESLint.version.split('.')[0])).toBeGreaterThanOrEqual(10);
    const config = await new ESLint().calculateConfigForFile('app/page.tsx');
    expect(config?.rules?.['react-hooks/rules-of-hooks']?.[0]).toBe(2);
    expect(config?.rules?.['@next/next/no-html-link-for-pages']?.[0]).toBe(2);
  });

  it('runs lint before the production npm build', () => {
    const manifest = JSON.parse(readFileSync('package.json', 'utf8'));
    expect(manifest.scripts.prebuild).toBe('npm run lint');
  });
});
