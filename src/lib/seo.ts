export const SITE_URL = "https://lexgraph.in";

export function absoluteUrl(path: string, siteUrl: string = SITE_URL): string {
  const normalized = path.startsWith("/") ? path : `/${path}`;
  return `${siteUrl.replace(/\/$/, "")}${normalized}`;
}

/**
 * Safely serialize JSON-LD for embedding in HTML.
 * Escapes < as \u003c so user/content strings cannot close the script tag.
 */
export function safeJsonLd(value: unknown): string {
  return JSON.stringify(value)
    .replace(/</g, "\\u003c")
    .replace(/\u2028/g, "\\u2028")
    .replace(/\u2029/g, "\\u2029");
}

export interface Crumb {
  name: string;
  path: string;
}

export function breadcrumbListLd(crumbs: Crumb[], siteUrl: string = SITE_URL): Record<string, unknown> {
  return {
    "@type": "BreadcrumbList",
    itemListElement: crumbs.map((crumb, index) => ({
      "@type": "ListItem",
      position: index + 1,
      name: crumb.name,
      item: absoluteUrl(crumb.path, siteUrl),
    })),
  };
}

export function legislationLd(input: {
  name: string;
  identifier?: string;
  url: string;
  isPartOf?: string;
  jurisdiction?: string;
  legislationDate?: string;
}): Record<string, unknown> {
  const node: Record<string, unknown> = {
    "@type": "Legislation",
    name: input.name,
    url: input.url,
    legislationJurisdiction: input.jurisdiction ?? "IN",
  };
  if (input.identifier) node.legislationIdentifier = input.identifier;
  if (input.isPartOf) node.isPartOf = { "@type": "Legislation", name: input.isPartOf, url: input.url };
  if (input.legislationDate) node.legislationDate = input.legislationDate;
  return node;
}

export function jsonLdGraph(nodes: Array<Record<string, unknown>>): Record<string, unknown> {
  return {
    "@context": "https://schema.org",
    "@graph": nodes,
  };
}
