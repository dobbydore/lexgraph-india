export const NODE_TYPES = [
  "JURISDICTION",
  "INSTRUMENT",
  "DIVISION",
  "PROVISION",
  "SUB_CLAUSE",
  "CASE",
] as const;

export type NodeType = (typeof NODE_TYPES)[number];

export const REVIEW_STATES = [
  "UNREVIEWED",
  "IN_REVIEW",
  "VERIFIED",
  "REJECTED",
  "SUPERSEDED",
] as const;

export type ReviewState = (typeof REVIEW_STATES)[number];

export const REL_TYPES = [
  "ENACTED_BY",
  "PART_OF",
  "SUB_CLAUSE",
  "ISSUED_UNDER",
  "CROSS_REF",
  "CITES",
  "INTERPRETS",
  "FOLLOWS",
  "DISTINGUISHES",
  "OVERRULES",
  "STRUCK_DOWN",
  "REPLACED_BY",
  "EQUIVALENT_TO",
  "AMENDED_BY",
  "REPEALED_BY",
] as const;

export type RelType = (typeof REL_TYPES)[number];

const INSTRUMENT_PREFIX = "IN_[A-Z]{2,3}_[0-9]{4}_[0-9A-Z]+";
const PROVISION_SEG =
  "(?:S1[A-Z]+|S[2-9][0-9]*[A-Z]*|S1[0-9]+[A-Z]*|ART[1-9][0-9]*[A-Z]*|R[1-9][0-9]*[A-Z]*)";

const VALIDATORS: Record<NodeType, RegExp> = {
  JURISDICTION: /^JUR_IN_(?:CENTRAL|[A-Z]{2})$/,
  INSTRUMENT: new RegExp(`^${INSTRUMENT_PREFIX}$`),
  DIVISION: new RegExp(
    `^${INSTRUMENT_PREFIX}:(?:PRELIM|CH[1-9][0-9]*[A-Z]*|PT[1-9][0-9]*[A-Z]*|ORD[1-9][0-9]*[A-Z]*|SCH[1-9][0-9]*)$`
  ),
  PROVISION: new RegExp(`^${INSTRUMENT_PREFIX}:${PROVISION_SEG}$`),
  SUB_CLAUSE: new RegExp(`^${INSTRUMENT_PREFIX}:${PROVISION_SEG}:[A-Z0-9_]+$`),
  CASE: /^CASE_[A-Z0-9_]{8,64}$/,
};

export function assertCanonicalId(nodeType: string, rawId: string): string {
  if (!Object.prototype.hasOwnProperty.call(VALIDATORS, nodeType)) {
    throw new Error(`Unknown nodeType rejected: "${nodeType}"`);
  }
  if (rawId !== rawId.trim() || rawId !== rawId.toUpperCase()) {
    throw new Error(`Non-normalized ID rejected: "${rawId}"`);
  }
  const re = VALIDATORS[nodeType as NodeType];
  if (!re.test(rawId)) {
    throw new Error(`Invalid ${nodeType} canonical ID: "${rawId}"`);
  }
  return rawId;
}

export function isCanonicalId(value: string): boolean {
  return value === value.trim() && NODE_TYPES.some(type => VALIDATORS[type].test(value));
}
