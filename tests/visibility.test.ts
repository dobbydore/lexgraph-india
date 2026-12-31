import { createHash } from "node:crypto";
import { DatabaseSync } from "node:sqlite";
import { expect, test, vi } from "vitest";
vi.mock("cloudflare:workers", () => ({ env: {} }));
import { filterUnverified, getBindings, readR2Json } from "../src/lib/server/content";
import { VISIBLE_EDGE } from "../src/lib/server/visibility";
import { EXACT_NODE_SQL, routeExactQuery } from "../src/lib/search";

test.each([
  ["16(2)", "S16:SUB_2"], ["Section 56(2) ICA", "S56:PARA_2"],
  ["73(3) ICA", "S73:PARA_3"], ["2(d)", "S2:CL_D"],
])("routes %s to an actual child identifier", (query, id) => {
  expect(routeExactQuery(query)).toMatchObject({ kind: "node", nodeId: "IN_CEN_1872_09:" + id });
});

test.each(["1(d) ICA", "Section 01 ICA", "IN_CEN_1872_09:S1", "IN_CEN_1872_09:S02"])(
  "invalid input %s cannot open the parent or fall through to full text", query => {
    expect(routeExactQuery(query)).toEqual({ kind: "invalid" });
  });

test("checks source, revision and snapshot even if the indexed row is stale", () => {
  const db = new DatabaseSync(":memory:");
  try {
    db.exec(`
      CREATE TABLE active_release (id,release_id);
      CREATE TABLE release_nodes (release_id,node_id,slug,node_type,code_label,title,citation,
        status,authority_score,revision_id,r2_key,editorial_review_state);
      CREATE TABLE legal_nodes (id,node_type);
      CREATE TABLE legal_revisions (revision_id,node_id,r2_key,editorial_review_state,source_evidence_id);
      CREATE TABLE source_evidence (evidence_id,review_state,page_or_para);
      INSERT INTO active_release VALUES(1,'R');
      INSERT INTO release_nodes VALUES('R','c','case','CASE','c','case','ref','status',1,'r1','key','VERIFIED');
      INSERT INTO legal_nodes VALUES('c','CASE');
      INSERT INTO legal_revisions VALUES('r1','c','key','VERIFIED','proof');
      INSERT INTO source_evidence VALUES('proof','VERIFIED','12');
      CREATE TABLE release_edges (release_id,source_id,target_id,rel_type,review_state,
        evidence_id,source_revision_id,target_revision_id);
      INSERT INTO release_edges VALUES('R','c','s','INTERPRETS','VERIFIED','proof','r1',NULL);
    `);
    const lookup = db.prepare(EXACT_NODE_SQL);
    const edge = db.prepare("SELECT 1 FROM release_edges re WHERE " + VISIBLE_EDGE);
    expect(lookup.get({ "?1": "c" })).toBeDefined();
    expect(edge.get()).toBeDefined();
    for (const change of ["legal_revisions SET editorial_review_state='UNREVIEWED'",
                          "release_nodes SET editorial_review_state='REJECTED'",
                          "legal_revisions SET r2_key='wrong'",
                          "source_evidence SET review_state='SUPERSEDED'"]) {
      db.exec("SAVEPOINT test; UPDATE " + change);
      expect(lookup.get({ "?1": "c" })).toBeUndefined();
      db.exec("ROLLBACK TO test; RELEASE test;");
    }
    for (const change of ["source_evidence SET page_or_para='  '", "release_edges SET review_state='UNREVIEWED'",
                          "release_edges SET source_revision_id='stale'", "source_evidence SET review_state='REJECTED'"]) {
      db.exec("SAVEPOINT test; UPDATE " + change);
      expect(edge.get()).toBeUndefined();
      db.exec("ROLLBACK TO test; RELEASE test;");
    }
  } finally {
    db.close();
  }
});

test("redacts mixed remote review flags recursively", () => {
  expect(filterUnverified({ list: [{ reviewState: "VERIFIED", review_state: "REJECTED" },
    { reviewState: "IN_REVIEW" }, { title: "visible" }]})).toEqual({ list: [{title: "visible"}] });
});

test("a bad R2 response never poisons the memory cache", async () => {
  const text = JSON.stringify({ id: "test" });
  const key = "nodes/" + createHash("sha256").update(text).digest("hex") + ".json";
  const bytes = (data: string) => ({ size: data.length, arrayBuffer: async () => new TextEncoder().encode(data).buffer });
  const get = vi.fn().mockResolvedValueOnce(bytes("{}")).mockResolvedValueOnce(bytes(text));
  const bindings = getBindings();
  const old = bindings.CONTENT_BUCKET;
  try {
    bindings.CONTENT_BUCKET = { get } as unknown as R2Bucket;
    await expect(readR2Json(key)).rejects.toThrow("digest mismatch");
    const good = await readR2Json(key);
    expect(good).toEqual({ id: "test" });
    if (good) good.id = "changed";
    expect(await readR2Json(key)).toEqual({ id: "test" });
    expect(get).toHaveBeenCalledTimes(2);
  } finally {
    bindings.CONTENT_BUCKET = old;
  }
});
