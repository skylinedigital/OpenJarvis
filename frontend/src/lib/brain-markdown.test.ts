import { describe, expect, it } from 'vitest';
import { brainLinkTarget, wikilinksToMarkdown } from './brain-markdown';

describe('wikilinks', () => {
  it('turns a target and an alias into a brain link', () => {
    const markdown = wikilinksToMarkdown('See [[Sample Alpha|the lab]] and [[Sample Recon]].');
    expect(markdown).toContain('[the lab](#wj:Sample%20Alpha)');
    expect(markdown).toContain('[Sample Recon](#wj:Sample%20Recon)');
    expect(brainLinkTarget('#wj:Sample%20Alpha')).toBe('Sample Alpha');
  });

  it('ignores ordinary markdown links', () => {
    expect(wikilinksToMarkdown('[docs](https://example.test)')).toBe('[docs](https://example.test)');
    expect(brainLinkTarget('https://example.test')).toBeNull();
  });
});
