# Indian Supreme Court Judgments — attribution

This project uses targeted judgment PDFs from the public **Indian Supreme Court Judgments** dataset, managed by **Dattam Labs** and distributed via the AWS Open Data Sponsorship Program.

- Dataset page: https://registry.opendata.aws/indian-supreme-court-judgments/
- Dataset source/architecture: https://github.com/vanga/indian-supreme-court-judgments
- Licence: Creative Commons Attribution 4.0 International (CC BY 4.0) — https://creativecommons.org/licenses/by/4.0/
- S3 bucket: `s3://indian-supreme-court-judgments/` (unsigned public HTTPS access)
- Coverage observed on 27 December 2026: 1950–2026 annual partitions; the source's registry description still states 1950–2025. Actual metadata row counts and PDF listing counts, separately dated, are in `phase5b_acquisition_addendum.json`. Annual partition presence does not establish completeness for any year.
- Transformation notice: only targeted English court-report PDFs were downloaded. PDF text was extracted locally with page boundaries for identity and source review. The private PDFs and page extraction can contain SCR reporter headnotes, adjacent cases and editorial material; this is not a clean judgment-body transcription and none of that material is published by this acquisition step. The ledger retains the original S3 object key, retrieval timestamp and SHA-256 digest.

This attribution applies only where AWS_OPEN_DATA records are used; the existing Mohori Bibee HISTORIC_ARCHIVE record is separate.
