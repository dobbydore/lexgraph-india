/// <reference types="astro/client" />
/// <reference types="@cloudflare/workers-types" />

declare namespace Cloudflare {
  interface Env {
    DB: D1Database;
    CONTENT_BUCKET: R2Bucket;
    ASSETS: Fetcher;
    ENVIRONMENT: string;
    PUBLIC_SITE_URL: string;
    MAX_GRAPH_NODES: string;
    PUBLIC_ENRICHMENT_ENABLED: string;
    ENRICHMENT_MODEL: string;
  }
}
