import { defineMiddleware } from "astro:middleware";
import { env } from "cloudflare:workers";
import {
  getTelemetrySnapshot,
  isTelemetryEnvironment,
  runWithTelemetry,
  telemetryHeaders,
} from "./lib/server/telemetry";

function withDynamicCacheHeaders(response: Response): Response {
  const headers = new Headers(response.headers);
  // Dynamic SSR and API responses always revalidate the active-release pointer.
  if (!headers.has("Cache-Control")) {
    headers.set("Cache-Control", "no-cache, must-revalidate");
  }
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}

export const onRequest = defineMiddleware(async (context, next) => {
  const bindings = env as unknown as { ENVIRONMENT?: string };
  if (!isTelemetryEnvironment(bindings?.ENVIRONMENT)) {
    return withDynamicCacheHeaders(await next());
  }

  return runWithTelemetry(async () => {
    const response = await next();
    const snapshot = getTelemetrySnapshot(context.url.pathname);
    const headers = new Headers(response.headers);
    headers.set("Cache-Control", "no-cache, must-revalidate");
    for (const [key, value] of Object.entries(telemetryHeaders(snapshot))) {
      headers.set(key, value);
    }
    console.log(JSON.stringify({ event: "lexgraph.telemetry", ...snapshot }));
    return new Response(response.body, {
      status: response.status,
      statusText: response.statusText,
      headers,
    });
  });
});
