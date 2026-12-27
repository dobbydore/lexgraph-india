import { AsyncLocalStorage } from "node:async_hooks";

export interface TelemetryState {
  rows_read: number;
  rows_written: number;
  duration: number;
  queries: number;
  release_id: string | null;
}

export interface TelemetrySnapshot {
  route: string;
  rows_read: number;
  rows_written: number;
  duration: number;
  queries: number;
  release_id: string | null;
}

const storage = new AsyncLocalStorage<TelemetryState>();

/** Staging-only telemetry is emitted for pilot and staging environments. */
export function isTelemetryEnvironment(environment: string | undefined): boolean {
  return environment === "pilot" || environment === "staging";
}

export function runWithTelemetry<T>(fn: () => Promise<T>): Promise<T> {
  return storage.run({ rows_read: 0, rows_written: 0, duration: 0, queries: 0, release_id: null }, fn);
}

export function recordD1Meta(meta: unknown): void {
  const state = storage.getStore();
  if (!state || !meta || typeof meta !== "object") return;
  const m = meta as Record<string, unknown>;
  const read = Number(m.rows_read);
  const written = Number(m.rows_written);
  const duration = Number(m.duration);
  if (Number.isFinite(read)) state.rows_read += read;
  if (Number.isFinite(written)) state.rows_written += written;
  if (Number.isFinite(duration)) state.duration += duration;
  state.queries += 1;
}

export function setActiveReleaseTelemetry(releaseId: string | null | undefined): void {
  const state = storage.getStore();
  if (state && releaseId) state.release_id = releaseId;
}

function wrapStatement(statement: D1PreparedStatement): D1PreparedStatement {
  return new Proxy(statement, {
    get(target, prop) {
      const value = (target as unknown as Record<PropertyKey, unknown>)[prop];
      if (typeof value !== "function") return value;
      if (prop === "bind") {
        return (...args: unknown[]) =>
          wrapStatement((target as unknown as { bind: (...a: unknown[]) => D1PreparedStatement }).bind(...args));
      }
      if (prop === "all") {
        return async (...args: unknown[]) => {
          const result = await (target as unknown as { all: (...a: unknown[]) => Promise<D1Result> }).all(...args);
          recordD1Meta(result?.meta);
          return result;
        };
      }
      if (prop === "run") {
        return async (...args: unknown[]) => {
          const result = await (target as unknown as { run: (...a: unknown[]) => Promise<D1Result> }).run(...args);
          recordD1Meta(result?.meta);
          return result;
        };
      }
      if (prop === "first") {
        return async (...args: unknown[]) => {
          // first() suppresses D1 meta; use all() so rows_read/duration are real.
          if (args.length > 0) {
            return (target as unknown as { first: (...a: unknown[]) => Promise<unknown> }).first(...args);
          }
          const result = await (target as unknown as { all: () => Promise<D1Result> }).all();
          recordD1Meta(result?.meta);
          const results = Array.isArray(result?.results) ? result.results : [];
          return results.length > 0 ? results[0] : null;
        };
      }
      return (value as (...a: unknown[]) => unknown).bind(target);
    },
  });
}

/** Proxy D1 so every query records its real engine meta into the request context. */
export function instrumentDatabase(db: D1Database): D1Database {
  return new Proxy(db, {
    get(target, prop) {
      if (prop === "prepare") {
        return (sql: string) =>
          wrapStatement((target as unknown as { prepare: (q: string) => D1PreparedStatement }).prepare(sql));
      }
      const value = (target as unknown as Record<PropertyKey, unknown>)[prop];
      return typeof value === "function" ? (value as (...a: unknown[]) => unknown).bind(target) : value;
    },
  });
}

export function getTelemetrySnapshot(route: string): TelemetrySnapshot {
  const state = storage.getStore();
  return {
    route,
    rows_read: Math.round((state?.rows_read ?? 0) * 1000) / 1000,
    rows_written: Math.round((state?.rows_written ?? 0) * 1000) / 1000,
    duration: Math.round((state?.duration ?? 0) * 1000) / 1000,
    queries: state?.queries ?? 0,
    release_id: state?.release_id ?? null,
  };
}

export function telemetryHeaders(snapshot: TelemetrySnapshot): Record<string, string> {
  const headers: Record<string, string> = {
    "X-Lexgraph-Telemetry": JSON.stringify({
      rows_read: snapshot.rows_read,
      rows_written: snapshot.rows_written,
      duration: snapshot.duration,
      release_id: snapshot.release_id,
    }),
    "Server-Timing": `d1;dur=${snapshot.duration};desc="rows_read=${snapshot.rows_read}; rows_written=${snapshot.rows_written}"`,
  };
  if (snapshot.release_id) headers["X-Lexgraph-Release"] = snapshot.release_id;
  return headers;
}
