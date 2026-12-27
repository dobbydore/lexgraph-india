import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { expect, test, vi } from "vitest";

vi.mock("cloudflare:workers", () => ({ env: {} }));
import { graphEgoPageSql } from "../src/lib/server/content";

const center = "IN_CEN_1872_09:S2";

test("graph ego plans use adjacency ranges, indexed endpoint probes, and a SQL page", () => {
  const db = new DatabaseSync(":memory:");
  try {
    db.exec(readFileSync("migrations/0001_initial_schema.sql", "utf8"));
    for (const flags of [{}, { expandSubclauses: false }, { expandSubclauses: true, includeCases: false, includeCross: false }]) {
      const sql = graphEgoPageSql(flags);
      const plan = db.prepare(`EXPLAIN QUERY PLAN ${sql}`).all({ "?1": center, "?2": 59, "?3": 0 });
      const details = plan.map(({ detail }) => String(detail));
      expect(details).toEqual(expect.arrayContaining([
        expect.stringMatching(/SEARCH re USING INDEX idx_rel_edges_source \(release_id=\? AND source_id=\?\)/),
        expect.stringMatching(/SEARCH re USING INDEX idx_rel_edges_target \(release_id=\? AND target_id=\?\)/),
        expect.stringMatching(/SEARCH nb USING INDEX sqlite_autoindex_release_nodes_1 \(release_id=\? AND node_id=\?\)/),
      ]));
      expect(details.filter((detail) => /SEARCH re .*\(release_id=\? AND source_id=\? AND target_id=\?\)/.test(detail))).toHaveLength(2);
      // CTE/temp B-tree scans sort/deduplicate only this center's candidate IDs.
      expect(details.filter((detail) => /SCAN (re|nb|release_edges|release_nodes|active_release)\b/.test(detail))).toEqual([]);
      expect(sql).toContain("LIMIT ?2 OFFSET ?3");
      console.log(JSON.stringify({ flags, details }));
    }
  } finally {
    db.close();
  }
});
