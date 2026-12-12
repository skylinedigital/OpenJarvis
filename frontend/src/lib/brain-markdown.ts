/** Turn Obsidian wikilinks into markdown links the preview can intercept. */
export function wikilinksToMarkdown(text: string): string {
  return text.replace(
    /\[\[([^\[\]|#]+?)(?:#[^\[\]|]*)?(?:\|([^\[\]]+))?\]\]/g,
    (_match, target: string, alias?: string) => {
      const label = (alias || target).trim();
      const encoded = encodeURIComponent(target.trim());
      // A hash URL survives react-markdown's link sanitizer. A custom
      // brain: scheme is stripped to an empty href.
      return `[${label}](#wj:${encoded})`;
    },
  );
}

export function brainLinkTarget(href: string | undefined): string | null {
  if (!href) return null;
  const marker = '#wj:';
  const index = href.indexOf(marker);
  if (index < 0) return null;
  const encoded = href.slice(index + marker.length);
  try {
    return decodeURIComponent(encoded);
  } catch {
    return encoded;
  }
}
