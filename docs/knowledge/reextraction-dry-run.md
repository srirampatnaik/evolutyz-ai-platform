# Offline re-extraction dry run (read-only)

Source: the rendered-HTML snapshots stored for the 27 current revisions (no network, no database writes). Extractor: commit `271c15c` plus the uncommitted title refinement (single unambiguous H1, otherwise URL slug; site root keeps its meta title). Chunk estimates use the real parser, cleaner and chunker with default settings; the estimator reproduces the existing chunk counts for all 27 current documents exactly.

| Page | New title | Text chars old > new | Visible chars | Chunks old > new | Notes |
|---|---|---|---|---|---|
| / | Evolutyz | AI & Product Engineering Partner | 2933 > 3639 | 7163 | 29 > 32 | generic site title kept on purpose (site root) |
| /careers | Build what's next with us | 232 > 5054 | 6906 | 1 > 19 | H1 present |
| /case-studies/affinitiv-test-automation | End-to-End Test Automation Delivers $1.9M Annual Savings | 212 > 4224 | 10981 | 1 > 5 | H1 present |
| /case-studies/aspen-dental-automation | Test Automation Accelerates Healthcare Delivery by 87% | 208 > 4696 | 11297 | 1 > 5 | H1 present |
| /case-studies/delta-dental-modernization | Customer Communications Platform Delivers $1.2M Annual Savings | 230 > 4785 | 11735 | 1 > 6 | H1 present |
| /case-studies/dominos-platform | Global Online Ordering Platform Enables Digital Commerce Across 43 Countries | 354 > 4677 | 11257 | 1 > 6 | H1 present |
| /case-studies/keypath-education | Test Automation Accelerates Release Velocity by 70% | 381 > 5006 | 11976 | 1 > 6 | H1 present |
| /case-studies/mastercard-platform | Microservices Modernization Delivers $2.1M Annual Impact | 227 > 4935 | 11649 | 1 > 6 | H1 present |
| /case-studies/meijer-mobile-commerce | Native Mobile Commerce Platform Drives $1.2M Annual Impact | 230 > 3690 | 9245 | 1 > 4 | H1 present |
| /case-studies/motor-data-platform | AI-Powered Automotive Data Platform Delivers $10M+ Annual Impact | 225 > 4572 | 11373 | 1 > 5 | H1 present |
| /case-studies/perdoceo-education | Cloud Transformation Delivers $8.2M Annual Value | 186 > 5492 | 13754 | 1 > 6 | H1 present |
| /case-studies/travogram-ai-platform | AI-Powered Social Travel Platform Delivers 20K+ Downloads | 206 > 3871 | 9787 | 1 > 4 | H1 present |
| /case-studies/vixxo-integration | Real-Time Integration Delivers $450K Annual Savings | 196 > 5026 | 11763 | 1 > 6 | H1 present |
| /case-studies/wendys-quality-engineering | Mobile & POS Test Automation Accelerating Releases by 87.5% | 233 > 3603 | 9164 | 1 > 4 | H1 present |
| /case-studies/worthington-industries | Enterprise Oracle EBS Support Accelerates Delivery by 40% | 212 > 4376 | 10729 | 1 > 5 | H1 present |
| /contact-us | Let's Connect | 273 > 808 | 1773 | 1 > 11 | H1 present |
| /industries/automotive | Automotive | 816 > 1356 | 2765 | 1 > 2 | H1 present |
| /industries/education | Education & Institutions | 776 > 1475 | 2952 | 1 > 2 | H1 present |
| /industries/financial-services | Financial Services | 760 > 1403 | 2830 | 1 > 2 | H1 present |
| /industries/qsr | Quick Service Restaurant | 704 > 1327 | 2730 | 1 > 2 | H1 present |
| /industries/retail-cpg | Retail & CPG | 721 > 1371 | 2812 | 1 > 2 | H1 present |
| /insights | Insights & Innovation | 103 > 1061 | 2955 | 1 > 1 | H1 present |
| /our-story | (none) | | | | no document: skipped as DUPLICATE_CONTENT of /our-story/ in the original crawl |
| /our-story/ | Our Story | 2396 > 2587 | 4424 | 2 > 3 | H1 present |
| /our-work | Case Studies | 3007 > 2431 | 6197 | 3 > 3 | H1 present |
| /services/data-ai-engineering | Data & AI Engineering | 419 > 612 | 2196 | 1 > 1 | H1 present |
| /services/digital-product-engineering | Digital Product Engineering | 505 > 733 | 2433 | 1 > 1 | H1 present |
| /services/quality-engineering | Quality Engineering & Automation | 390 > 673 | 2302 | 1 > 1 | H1 present |

Totals (27 pages): text 17135 > 83483 characters, chunks 58 > 150.
- Extraction failures: none. Duplicate extracted content between pages: none. Pages whose text is unchanged: none (all 27 get a new revision).
- Unique titles: 27 of 27 (the old crawl had 1 title for 27 documents).
- Content loss check on `/our-work` and `/our-story/`: the only old paragraph missing in the new text is the generic title heading.
- All 27 existing documents are PENDING / UNDETERMINED / PUBLIC_CRAWLED, so superseding them loses no approval or permission.
- The thin service pages stay short (about 600-730 characters): the rendered services pages themselves hold little text.
- New client figures now visible (examples): Affinitiv $1.9M, Mastercard $2.1M, Vixxo $450K, Delta Dental $1.2M, Domino's $4.8B revenue and 20,000+ stores; review them with the existing flagged claims before any permission is granted.

## Controlled re-ingestion operation (prepared, not run)

`app/brain/crawler/snapshot_reingest.py` (`reingest_source_from_snapshots`, uncommitted, tested): reads each stored snapshot, extracts it, and calls the existing `ingest_extracted_page`. Result per page: a new revision and a NEW document (PENDING / UNDETERMINED / PUBLIC_CRAWLED, approval and permission never copied); when the new document is processed the existing hook supersedes the old one (kept as history, excluded from retrieval). No network, no crawl.

