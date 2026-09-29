# Test Plan: Natural Language Video Search and Clip Extraction

## 1. Test Overview
This test plan maps unit, integration, and subprocess tests for the EvidenceGuard video search MVP.

## 2. Test Coverage Mapping
| Target Codepath | Test Category | Validation Checks |
|---|---|---|
| `POST /api/videos/upload` | Integration | - File extension validation (MP4/MOV allowed, others blocked)<br>- File size constraints (exceeding `MAX_UPLOAD_MB` returns 413)<br>- Postgres db record creation with 'processing' status |
| `GET /api/search` | Unit / Integration | - Validates keyword parsing (`camera_id`, `start_ts`, `end_ts`, `object_label`) from query parameters<br>- Checks vector similarity retrieval from Qdrant<br>- Combines vector hits with object tag filters from PostgreSQL |
| `GET /api/videos/{video_id}/clip` | Subprocess | - Verification of dynamic FFmpeg start/end parameters (must be within video duration bounds)<br>- Validates error response (404) if video ID is not found in Postgres<br>- Verifies LRU file cache hit/miss logic and disk clean-up on eviction |

## 3. Subprocess & Mocking Strategy
- **FFmpeg Execution Mocking**: During test execution, calls to the FFmpeg dynamic cutter should mock the subprocess execution to return a static sample MP4 file. This isolates the API logic from actual video encoding during unit tests.
- **Qdrant DB Mocking**: Use an in-memory Qdrant client (`QdrantClient(location=":memory:")`) in test configurations to avoid networking dependencies.
- **Postgres DB Mocking**: Use SQLite in-memory database (`sqlite:///:memory:`) using SQL Alchemy session maker overrides.

## 4. Test Cases
### TC-01: Ingestion Type Validation
- **Input**: Upload a file named `hack.sh`.
- **Expected Outcome**: HTTP 400 Bad Request stating unsupported extension.

### TC-02: Search Parameter Combination
- **Input**: Query `/search?q=person&camera_id=gate-north&start_ts=10.0&end_ts=20.0`
- **Expected Outcome**: SQL search correctly constructs Qdrant filter condition for `camera_id == "gate-north"` and `timestamp` between `10.0` and `20.0`.

### TC-03: Dynamic Cut Boundary Protection
- **Input**: Query `/api/videos/uuid/clip?start=-5.0&end=5.0`
- **Expected Outcome**: Endpoint adjusts start offset to `0.0` to avoid FFmpeg failures, returning HTTP 200 with truncated clip starting from beginning.
