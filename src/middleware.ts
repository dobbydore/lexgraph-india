import { defineMiddleware } from "astro:middleware";
import { env } from "cloudflare:workers";
import {
  getTelemetrySnapshot,
  isTelemetryEnvironment,
  runWithTelemetry,
  telemetryHeaders,
} from "./lib/server/telemetry";

interface MiddlewareBindings {
  ENVIRONMENT?: string;
  DB?: D1Database;
  CONTENT_BUCKET?: R2Bucket;
}

function requestHostname(request: Request, url: URL): string {
  const headerHost = request.headers.get("host");
  if (headerHost) return headerHost.split(":")[0]?.toLowerCase() ?? "";
  return url.hostname.toLowerCase();
}

function shouldNoindex(environment: string | undefined, hostname: string): boolean {
  return environment !== "production" || hostname.endsWith(".workers.dev");
}

function finalizeResponse(
  response: Response,
  options: { telemetry?: Record<string, string>; noindex: boolean }
): Response {
  const headers = new Headers(response.headers);
  // Dynamic SSR and API responses always revalidate the active-release pointer.
  if (!headers.has("Cache-Control")) {
    headers.set("Cache-Control", "no-cache, must-revalidate");
  }
  if (options.noindex) {
    headers.set("X-Robots-Tag", "noindex, nofollow");
  }
  if (options.telemetry) {
    for (const [key, value] of Object.entries(options.telemetry)) {
      headers.set(key, value);
    }
  }
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}

export const onRequest = defineMiddleware(async (context, next) => {
  const bindings = env as unknown as MiddlewareBindings;
  const environment = bindings?.ENVIRONMENT;
  if (environment === "production" && (!bindings.DB || !bindings.CONTENT_BUCKET)) {
    return new Response("Production storage is unavailable", {
      status: 503, headers: { "Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow" },
    });
  }
  const hostname = requestHostname(context.request, context.url);
  const noindex = shouldNoindex(environment, hostname);

  if (!isTelemetryEnvironment(environment)) {
    return finalizeResponse(await next(), { noindex });
  }

  return runWithTelemetry(async () => {
    const response = await next();
    const snapshot = getTelemetrySnapshot(context.url.pathname);
    console.log(JSON.stringify({ event: "lexgraph.telemetry", ...snapshot }));
    return finalizeResponse(response, {
      noindex,
      telemetry: telemetryHeaders(snapshot),
    });
  });
});
