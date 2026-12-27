import re

NODE_TYPES = (
    "JURISDICTION",
    "INSTRUMENT",
    "DIVISION",
    "PROVISION",
    "SUB_CLAUSE",
    "CASE",
)

REVIEW_STATES = (
    "UNREVIEWED",
    "IN_REVIEW",
    "VERIFIED",
    "REJECTED",
    "SUPERSEDED",
)

REL_TYPES = (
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
)

INSTRUMENT_PREFIX = r"IN_[A-Z]{2,3}_[0-9]{4}_[0-9A-Z]+"
PROVISION_SEG = r"(?:S1[A-Z]+|S[2-9][0-9]*[A-Z]*|S1[0-9]+[A-Z]*|ART[1-9][0-9]*[A-Z]*|R[1-9][0-9]*[A-Z]*)"

VALIDATORS: dict[str, re.Pattern[str]] = {
    "JURISDICTION": re.compile(r"^JUR_IN_(?:CENTRAL|[A-Z]{2})$"),
    "INSTRUMENT": re.compile(rf"^{INSTRUMENT_PREFIX}$"),
    "DIVISION": re.compile(
        rf"^{INSTRUMENT_PREFIX}:(?:PRELIM|CH[1-9][0-9]*[A-Z]*|PT[1-9][0-9]*[A-Z]*|ORD[1-9][0-9]*[A-Z]*|SCH[1-9][0-9]*)$"
    ),
    "PROVISION": re.compile(rf"^{INSTRUMENT_PREFIX}:{PROVISION_SEG}$"),
    "SUB_CLAUSE": re.compile(rf"^{INSTRUMENT_PREFIX}:{PROVISION_SEG}:[A-Z0-9_]+$"),
    "CASE": re.compile(r"^CASE_[A-Z0-9_]{8,64}$"),
}


def assert_canonical_id(node_type: str, raw_id: str) -> str:
    if node_type not in VALIDATORS:
        raise ValueError(f'Unknown node_type rejected: "{node_type}"')
    if raw_id != raw_id.strip() or raw_id != raw_id.upper():
        raise ValueError(f'Non-normalized ID rejected: "{raw_id}"')
    if not VALIDATORS[node_type].fullmatch(raw_id):
        raise ValueError(f'Invalid {node_type} canonical ID: "{raw_id}"')
    return raw_id
