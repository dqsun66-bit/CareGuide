# Hospital Knowledge Lifecycle Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Preserve other workers' changes.

**Goal:** Complete the five approved hospital knowledge improvements with reproducible tests.

**Architecture:** Reuse the current scoped hospital corpus and hybrid registry. Add a read-only map-identity adapter for AgentArts, scoped duplicate/freshness checks, and a reviewed provenance-preserving ingestion/context pipeline. Existing frozen corpora and indexes remain compatible.

**Tech Stack:** Python, FastAPI, Pydantic, BM25, existing Chroma/embedding adapters, pytest.

## Task 1 — Official guide routing

Files: new `careguide/hospital_guide.py`, `tests/test_hospital_guide_gateway.py`; modify `careguide/api.py`, `careguide/agentarts_turn.py`.

- [x] Write identity/HTTP/AgentArts regressions: `assert result['status']=='found'`; mismatched city/address and multiple campuses must have `evidence==[]`; a saved hospital must be reused, a model-only hospital must not.
- [x] Run `.venv/Scripts/python.exe -m pytest tests/test_hospital_guide_gateway.py -q` and confirm failures before implementation.
- [x] Implement `POST /hospital-guide` with explicit hospital identity, deterministic campus matching and existing registry lookup; adapt signed-state registration follow-ups. Retain Hefei sources only when the corpus does not cover the hospital, never when retrieval failed.
- [x] Re-run new and existing AgentArts tests; review diff.

## Task 2 — Scoped duplicates and query-time validity

Files: `careguide/hospital_corpus/dedup.py`, `store.py`, `retrieval.py`, `careguide/tools.py`, targeted tests.

- [x] Test identical text in distinct business scopes is retained; same-scope exact duplicates block publication; changed numbers/negations are not silently collapsed.
- [x] Test `search_with_report(..., today=after_expiry).evidence == ()` with zero query embedding calls; supporting-source expiry also removes unsupported facts.
- [x] Run failing tests, implement minimal scoped detection and validity filters, then run hospital processing/store/retrieval suites.

## Task 3 — Reviewed ingestion and provenance

Files: `careguide/hospital_corpus/chunking.py`, optional provenance models, new ingestion module/CLI and tests.

- [x] Test `normalized_text[chunk.start:chunk.end] == chunk.content`; scope, source hash and policy identity remain stable; lists retain complete steps.
- [x] Test HTML cleanup excludes scripts/navigation; candidates cannot become published records without review; changing the source revision invalidates stale review.
- [x] Implement candidate preparation and explicit reviewed materialization feeding existing `write_corpus`/index tooling; no changes to existing raw corpora or paid index without validation.
- [x] Run old processing tests and new end-to-end local preparation/publication tests.

## Task 4 — Context consolidation and overlap evaluation

Files: new corpus context/evaluation helpers, CLI and targeted tests.

- [x] Test overlapping same-document/same-revision ranges combine without repeated text; different hospitals, revisions or category stay separate; mismatched intervals are rejected.
- [x] Run failing tests; implement consolidation and call it before evidence presentation where provenance exists.
- [x] Evaluate `overlap in [0,60,90,120]` with max600 on boundary-focused reviewed fixtures; report retrieval coverage, duplicate characters and packed context size. Include observed limitations; do not label character counts as token counts.

## Task 5 — Integration, independent review and deployment verification

- [x] Run all relevant pytest suites; run source validation and offline evaluation; inspect reports for omissions or false success.
- [x] Request independent specification and Python/security review; resolve significant findings and rerun affected tests.
- [x] Commit and push only reviewed source/docs/tests to user's fork. Verify own listener identities, reload local backend/gateway, then exercise real read-only hospital guide and public workflow if available. Record phone verification separately.
- [x] Document final counts, evidence, active service revision and any cloud/manual acceptance gaps.

## Completion evidence

2026-12-05: 599 related tests passed; 45 frozen official retrieval cases passed with zero scope violations; corpus validation valid15 hospitals/41 sources/46records. Independent routing and ingestion/provenance reviews approved. Final local backend revision c348ff0526f027e6 verified. Public single-turn and continued checks recorded separately in docs/agentarts/knowledge-lifecycle-verification-2026-12-05.md; phone verification is not claimed. Real HTML candidates remain unapproved.
