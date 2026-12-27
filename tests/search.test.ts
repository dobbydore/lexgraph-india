import { describe, expect, it } from "vitest";
import { routeExactQuery, sanitizeFtsQuery } from "../src/lib/search";

describe("exact identifier router", () => {
  it('routes "Section 1 ICA" to the instrument root (no standalone S1 node)', () => {
    expect(routeExactQuery("Section 1 ICA")).toEqual({
      kind: "node",
      nodeId: "IN_CEN_1872_09",
      matchedBy: "section",
    });
  });

  it("routes exact section + Act queries", () => {
    expect(routeExactQuery("Section 25 of the Indian Contract Act, 1872")).toEqual({
      kind: "node",
      nodeId: "IN_CEN_1872_09:S25",
      matchedBy: "section",
    });
    expect(routeExactQuery("S. 11 ICA")).toEqual({
      kind: "node",
      nodeId: "IN_CEN_1872_09:S11",
      matchedBy: "section",
    });
    expect(routeExactQuery("2(d) ICA")).toEqual({
      kind: "node",
      nodeId: "IN_CEN_1872_09:S2:CL_D",
      matchedBy: "section",
    });
  });

  it("routes canonical IDs directly", () => {
    expect(routeExactQuery("IN_CEN_1872_09:S2:CL_D")).toEqual({
      kind: "node",
      nodeId: "IN_CEN_1872_09:S2:CL_D",
      matchedBy: "canonical_id",
    });
    expect(routeExactQuery("CASE_1903_PC_MOHORI_BIBEE")).toEqual({
      kind: "node",
      nodeId: "CASE_1903_PC_MOHORI_BIBEE",
      matchedBy: "canonical_id",
    });
  });

  it("asks for Act scope on a bare section", () => {
    const route = routeExactQuery("Section 1");
    expect(route.kind).toBe("scope_required");
  });

  it("does not treat 250, 25A, or 25 as exact routes without an Act", () => {
    expect(routeExactQuery("25").kind).toBe("none");
    expect(routeExactQuery("250").kind).toBe("none");
    expect(routeExactQuery("25A").kind).toBe("none");
  });

  it("does not over-match numeric substrings with an Act", () => {
    expect(routeExactQuery("250 ICA")).toMatchObject({
      kind: "node",
      nodeId: "IN_CEN_1872_09:S250",
    });
    expect(routeExactQuery("25A ICA")).toMatchObject({
      kind: "node",
      nodeId: "IN_CEN_1872_09:S25A",
    });
  });
});

describe("FTS5 query sanitizer", () => {
  it("builds quoted AND-prefix tokens", () => {
    expect(sanitizeFtsQuery("consideration contract")).toBe('"consideration"* AND "contract"*');
  });

  it("returns null for punctuation-only input", () => {
    expect(sanitizeFtsQuery("!!! ... ???")).toBeNull();
  });

  it("returns null for Hindi-only input", () => {
    expect(sanitizeFtsQuery("अनुबंध अधिनियम")).toBeNull();
  });

  it("returns null for empty input", () => {
    expect(sanitizeFtsQuery("   ")).toBeNull();
  });
});
