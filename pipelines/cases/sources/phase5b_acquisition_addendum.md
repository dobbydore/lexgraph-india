# Phase 5B.1 acquisition addendum — 27 December 2026

**41 of the 49 targeted judgments now have source evidence; eight remain pending.** That is 36 reconciled Supreme Court PDFs and five newly frozen historic report facsimiles. Mohori Bibee is the separate, pre-existing Phase 5A reviewed record. No new human verification, publication, registry edit, commit or remote write occurred.

The [sanitized inventory](phase5b_acquisition_addendum.json) covers all 50 case IDs with source status, hashes, dated partition counts and exact blockers. The [attempt register](phase5b_attempts.json) lists checked routes and safe next actions. The baseline private `acquisition_ledger.json` was not modified.

## Five newly acquired judgments

| Case | Source interval | What still needs review |
|---|---|---|
| Lalman Shukla v. Gauri Datt | [Allahabad Law Journal Reports, vol. 11, pp. 489–493](https://archive.org/details/dli.calcutta.06751/page/n492/mode/1up) | Exact parties and disposition, but the manifest's `ILR 40 All 313` is not corroborated. The report lists 13 March and 17 April 1913; verify which is the decision date. |
| Abdul Aziz v. Masum Ali | [Allahabad Law Journal Reports, vol. 12, pp. 351–355](https://archive.org/details/dli.calcutta.06752/page/n365/mode/1up) | Exact parties and complete report; the `AIR 1914 All 22` parallel is not independently established by this scan. |
| Chikkam Ammiraju v. Chikkam Seshamma | [AIR 1918 Mad 414–416](https://archive.org/details/dli.ernet.469868/page/n497/mode/1up) | AIR heading gives decision date **23 February 1917**, separate from 1918 reporter year. Verify the requested ILR parallel. |
| Har Bhajan Lal v. Har Charan Lal | [AIR 1925 All 539](https://archive.org/details/dli.ernet.285670/page/n605/mode/1up) | One page, including part of another case above the judgment. Isolate the judicial text before editorial use. |
| Khan Gul v. Lakha Singh | [AIR 1928 Lah 609–627](https://archive.org/details/dli.ernet.286039/page/n681/mode/1up) | The image, not its unreliable OCR, shows First Appeal No. 2569 of 1922, 2 April 1928 and a five-judge bench. The case ends at “Reference answered” on p. 627. |

Internet Archive hosts these Digital Library of India facsimiles of public-domain report editions; it is not the deciding court. The selected original scan leaves and per-page uncorrected Tesseract OCR are frozen outside Git. Their raw pages can include reporter commentary and adjacent cases. The status is **source acquired**, not authorization to publish or use OCR as legal text. The reviewer must check page images for passages, dates, coram, quoted words and exact judgment-body boundaries.

## Eight pending

| Status | Cases | Blocker |
|---|---|---|
| Exact report missing | Durga Prasad, Chinnaya, Kedar Nath, Rajlukhy Dabee, Raghava Chariar, Raghunath Prasad | Located some catalogues and near volumes; none established the exact judgment and permitted complete page interval. Court portals had coverage/access gaps, a TLS or timeout error, or CAPTCHA. No bypass attempted. Rajlukhy's proposed Section 25 assessment remains unevidenced. |
| Identity conflict | Food Corporation of India v. Mazdoor Shakti Mandali | The acquired **candidate** is Vikas Majdoor Kamdar Sahkari Mandli, 12 November 2007, [2007] 11 SCR 1038, Civil Appeal Nos. 7440/2000 and 2540/2002. It concerns Section 70, but topic alone does not resolve the different respondent or establish `(2007) 13 SCC 544`. The candidate is quarantined and not counted. |
| Identity conflict | Vedanta Ltd. v. Emirates Trading Agency LLC | No matching party pair in the frozen 2017 AWS metadata, and the official search routes did not establish `(2017) 13 SCC 243`. No Trimex, Shenzen Shandong, Balasore Alloys or other substitution was made. |

## Reconciliation and verification

- Rehashed all 36 original PDFs and their ordered page-text payloads; all document/text hashes matched. The live unsigned catalogue listed 43,614 English PDF objects across 77 annual partitions (1950–2026; no empty annual prefixes); the earlier, separate metadata snapshot contains 43,620 rows and 38,439 distinct nonempty keys. Neither implies complete case coverage. The AWS Registry identifies Dattam Labs and CC BY 4.0; it still describes 1950–2025. The [attribution note](aws_sc_attribution.md) distinguishes those observations.
- Ten of the 36 cases had a second listed object location. The ten alternate locators were fetched once and compared by SHA-256; all matched the corresponding frozen original. No original PDF was fetched again. The 36 accepted document hashes are unique. The frozen metadata has 96 neutral strings attached to more than one index identity; acquisition now rejects such a collision for the requested case.
- With PyMuPDF 1.26.7, 21 of 36 text payloads reproduced byte-for-byte, 14 were equivalent after whitespace/compatibility normalization, and Central Inland's PDF pages 16 and 27 still differed by one character each after normalization. The frozen text was not changed; check those two page images before using quotations. The 36 scans use SCR page windows and may contain unrelated content and headnotes.
- In the sources, Satyabrata Ghose was decided **16 November 1953**, Bhagwandas Kedia **30 August 1965**, and the judgment spells **Hakam Singh**. Twelve acquired cases have manifest year versus index decision-year differences; report years and decision dates must remain separate. The 2025 report faces also show three one-day disagreements with the index: Godrej **3 February**, K.R. Suresh **2 May**, and Vijaya Bank **14 May**. See machine inventory for anchors; no metadata edit was made here.
- Repaired the fetcher to join index paths to listed keys, enumerate S3 pages, compare alternate bytes, quarantine conflicting identities/hashes, and atomically resume in a separate checkpoint. The private evidence includes `aws_acquisition_checkpoint.v2.json`, `aws_object_catalog.v2.json`, `historical_scan_ledger.v2.json` and one FCI quarantine record. The original ledger remains unchanged.

From the repository root, offline verification (with the private evidence mounted):

```sh
python3 -m unittest -v pipelines.cases.test_acquisition
python3 pipelines/cases/reconcile_acquisition.py | cmp - pipelines/cases/sources/phase5b_acquisition_addendum.json
```

A normal AWS resume uses `python3 pipelines/cases/fetch_aws_sc.py`; only add `--refresh-object-catalog` when a new live listing is needed. A source acquisition or a technical recheck is not a review decision. Keep unreviewed materials out of public release artifacts.
