import { AsyncLocalStorage } from "node:async_hooks";

export interface TelemetryState {
  rows_read: number;
  rows_written: number;
  duration: number;
  d1_queries: number;
  d1_statements: number;
  release_id: string | null;
  served_by_region: string | null;
}

export interface TelemetrySnapshot {
  route: string;
  rows_read: number;
  rows_written: number;
  duration: number;
  d1_queries: number;
  d1_statements: number;
  release_id: string | null;
  served_by_region: string | null;
}

const storage = new AsyncLocalStorage<TelemetryState>();

/** Staging-only telemetry is emitted for pilot and staging environments. */
export function isTelemetryEnvironment(environment: string | undefined): boolean {
  return environment === "pilot" || environment === "staging";
}

export function runWithTelemetry<T>(fn: () => Promise<T>): Promise<T> {
  return storage.run(
    {
      rows_read: 0,
      rows_written: 0,
      duration: 0,
      d1_queries: 0,
      d1_statements: 0,
      release_id: null,
      served_by_region: null,
    },
    fn
  );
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
  if (typeof m.served_by_region === "string" && m.served_by_region.length > 0) {
    state.served_by_region = m.served_by_region;
  }
}

/** Count one D1 round-trip (batch counts once) and its SQL statements. */
export function recordD1Query(statements = 1): void {
  const state = storage.getStore();
  if (!state) return;
  state.d1_queries += 1;
  state.d1_statements += statements;
}

export function setActiveReleaseTelemetry(releaseId: string | null | undefined): void {
  const state = storage.getStore();
  if (state && releaseId) state.release_id = releaseId;
}

const rawStatements = new WeakMap<object, D1PreparedStatement>();

function wrapStatement(statement: D1PreparedStatement): D1PreparedStatement {
  const wrapped = new Proxy(statement, {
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
          recordD1Query(1);
          return result;
        };
      }
      if (prop === "run") {
        return async (...args: unknown[]) => {
          const result = await (target as unknown as { run: (...a: unknown[]) => Promise<D1Result> }).run(...args);
          recordD1Meta(result?.meta);
          recordD1Query(1);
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
          recordD1Query(1);
          const results = Array.isArray(result?.results) ? result.results : [];
          return results.length > 0 ? results[0] : null;
        };
      }
      return (value as (...a: unknown[]) => unknown).bind(target);
    },
  });
  rawStatements.set(wrapped, statement);
  return wrapped;
}

function unwrapStatement(statement: D1PreparedStatement): D1PreparedStatement {
  return rawStatements.get(statement as unknown as object) ?? statement;
}

/** Proxy D1 so every query/batch records its real engine meta into the request context. */
export function instrumentDatabase(db: D1Database): D1Database {
  return new Proxy(db, {
    get(target, prop) {
      if (prop === "prepare") {
        return (sql: string) =>
          wrapStatement((target as unknown as { prepare: (q: string) => D1PreparedStatement }).prepare(sql));
      }
      if (prop === "batch") {
        return async (statements: D1PreparedStatement[]) => {
          const raw = statements.map(unwrapStatement);
          const results = await (
            target as unknown as { batch: (s: D1PreparedStatement[]) => Promise<D1Result[]> }
          ).batch(raw);
          for (const result of results) recordD1Meta(result?.meta);
          recordD1Query(raw.length);
          return results;
        };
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
    d1_queries: state?.d1_queries ?? 0,
    d1_statements: state?.d1_statements ?? 0,
    release_id: state?.release_id ?? null,
    served_by_region: state?.served_by_region ?? null,
  };
}

export function telemetryHeaders(snapshot: TelemetrySnapshot): Record<string, string> {
  const body: Record<string, unknown> = {
    rows_read: snapshot.rows_read,
    rows_written: snapshot.rows_written,
    duration: snapshot.duration,
    d1_queries: snapshot.d1_queries,
    d1_statements: snapshot.d1_statements,
    release_id: snapshot.release_id,
  };
  if (snapshot.served_by_region) body.served_by_region = snapshot.served_by_region;
  const headers: Record<string, string> = {
    "X-Lexgraph-Telemetry": JSON.stringify(body),
    "Server-Timing": `d1;dur=${snapshot.duration};desc="rows_read=${snapshot.rows_read}; rows_written=${snapshot.rows_written}; d1_queries=${snapshot.d1_queries}"`,
  };
  if (snapshot.release_id) headers["X-Lexgraph-Release"] = snapshot.release_id;
  return headers;
}
