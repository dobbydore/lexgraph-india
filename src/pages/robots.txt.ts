import type { APIRoute } from "astro";
import { env } from "cloudflare:workers";

export const prerender = false;

export const GET: APIRoute = ({ request, url }) => {
  const bindings = env as unknown as { ENVIRONMENT?: string };
  const headerHost = request.headers.get("host");
  const hostname = (headerHost ? headerHost.split(":")[0] : url.hostname)?.toLowerCase() ?? "";
  const noindex = bindings?.ENVIRONMENT !== "production" || hostname.endsWith(".workers.dev");
  const body = noindex ? "User-agent: *\nDisallow: /\n" : "User-agent: *\nAllow: /\n";
  return new Response(body, {
    status: 200,
    headers: {
      "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "no-cache, must-revalidate",
    },
  });
};
