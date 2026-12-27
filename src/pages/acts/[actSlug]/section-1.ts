import type { APIRoute } from "astro";
import { getActPageDataBySlug } from "../../../lib/server/content";

export const prerender = false;

export const GET: APIRoute = async ({ params }) => {
  const actSlug = params.actSlug ?? "";
  const page = actSlug ? await getActPageDataBySlug(actSlug) : null;
  if (!page) {
    return new Response("Not found", { status: 404, headers: { "Content-Type": "text/plain" } });
  }
  return new Response(null, {
    status: 301,
    headers: { Location: `/acts/${actSlug}` },
  });
};
