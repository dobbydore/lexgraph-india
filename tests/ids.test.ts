import { describe, expect, it } from "vitest";
import { assertCanonicalId } from "../src/lib/ids";

describe("canonical ID validators (mirrors pipelines/common/ids.py)", () => {
  const badProvisions = [
    "IN_CEN_1872_09:S1",
    "IN_CEN_1872_09:S01",
    "IN_CEN_1872_09:S001",
    "IN_CEN_1872_09:ART01",
    "IN_CEN_1872_09:S1 ",
    "IN_CEN_1872_09:S+1",
    "IN_CEN_1872_09:S1.0",
    "IN_CEN_1872_09:S",
    "X:S25",
  ];

  it.each(badProvisions)("rejects bad PROVISION %s", (bad) => {
    expect(() => assertCanonicalId("PROVISION", bad)).toThrow();
  });

  it.each([
    ["SUB_CLAUSE", "IN_CEN_1872_09:S1:CL_A"],
    ["SUB_CLAUSE", "X:S25:CL_A"],
    ["JURISDICTION", "INVALID"],
  ])("rejects bad %s %s", (nodeType, bad) => {
    expect(() => assertCanonicalId(nodeType, bad)).toThrow();
  });

  it("rejects unknown node types", () => {
    expect(() => assertCanonicalId("UNKNOWN_TYPE", "IN_CEN_1872_09")).toThrow();
  });

  it.each([
    ["PROVISION", "IN_CEN_1872_09:S1A"],
    ["PROVISION", "IN_CEN_1872_09:S19A"],
    ["PROVISION", "IN_CEN_1950_01:ART1"],
  ])("accepts valid %s %s", (nodeType, good) => {
    expect(assertCanonicalId(nodeType, good)).toBe(good);
  });

  const pilotNodes: Array<[string, string]> = [
    ["IN_CEN_1872_09", "INSTRUMENT"],
    ["IN_CEN_1872_09:PRELIM", "DIVISION"],
    ["IN_CEN_1872_09:CH2", "DIVISION"],
    ["IN_CEN_1872_09:S2", "PROVISION"],
    ["IN_CEN_1872_09:S11", "PROVISION"],
    ["IN_CEN_1872_09:S25", "PROVISION"],
    ["IN_CEN_1872_09:S2:CL_D", "SUB_CLAUSE"],
    ["CASE_1903_PC_MOHORI_BIBEE", "CASE"],
  ];

  it.each(pilotNodes)("accepts pilot node %s (%s)", (id, nodeType) => {
    expect(assertCanonicalId(nodeType, id)).toBe(id);
  });

  it("rejects non-normalized whitespace or lowercase", () => {
    expect(() => assertCanonicalId("INSTRUMENT", " in_cen_1872_09 ")).toThrow();
    expect(() => assertCanonicalId("INSTRUMENT", "IN_CEN_1872_09 ")).toThrow();
  });
});
