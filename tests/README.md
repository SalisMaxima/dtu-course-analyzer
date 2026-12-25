# DTU Course Analyzer - Test Suite

This directory contains validation and integration tests for the DTU Course Analyzer project.

## Test Files

### `validate_refactor.py`
Structural validation of the Phase 1 refactoring (14 tests):
- Directory structure validation
- Configuration module testing
- Utilities (logger, prepender) testing
- Parser modules (base, grade, review) testing
- Scraper modules (async, threaded) testing
- Analysis and validation modules testing
- Full import chain integration test

**Run with:**
```bash
python3 tests/validate_refactor.py
```

### `validate_pipeline.py`
End-to-end pipeline validation (5 tests):
- Configuration paths verification
- Parser pipeline with sample data
- Validation pipeline with course data
- Analysis pipeline with percentile calculation
- Backward compatibility verification

**Run with:**
```bash
python3 tests/validate_pipeline.py
```

### `course_utils.test.js`
Behaviour of the shared extension helpers in `extension/js/course-utils.js`:
- Grade normalization and percentage calculation
- Feedback confidence boundaries (10 and 30 responses)
- Metric colour scale (red to green, clamped)
- Course-id validation, deduplication, and the four-course comparison limit
- `chrome.storage` round-trip, including rejection when storage reports an error

Uses the built-in `node:test` runner only - no npm install required.

**Run with:**
```bash
node --test tests/
```

### `test_extension_updates.py`

`pytest tests/test_extension_updates.py` builds both store ZIPs and exercises
the background scripts with real IndexedDB and intercepted HTTPS requests.
The browser test uses installed Google Chrome or Playwright Chromium, and
skips if neither is installed. Browser extension events are simulated; also
load the packaged extensions before submission.

### `test_installed_updates.py`

Run the opt-in live checks from a clean publicly pushed commit with
Chromium, Firefox and geckodriver installed:
`DTU_TEST_FEED_COMMIT=$(git rev-parse HEAD) pytest tests/test_installed_updates.py`.
The temporary packages use the commit's real GitHub feed instead of `master`
and a deliberately different bundled hash. A test-only observer checks the
daily alarm and requires exactly marker, dataset, marker across install and
an accelerated alarm. It does not mock the network or grant host permissions.
The separate `-k public_cors` check uses a regular, unprivileged Chrome page
to verify that the host serves both resources with readable CORS responses.

## Running All Tests

Run both validation scripts:
```bash
python3 tests/validate_refactor.py && python3 tests/validate_pipeline.py
```

Run the extension helper tests:
```bash
node --test tests/
```

## Test Coverage

These tests validate:
- ✅ All 7 module directories exist with proper `__init__.py` files
- ✅ Configuration system loads and provides correct values
- ✅ Utility modules (logger, prepender) work correctly
- ✅ Parser modules process data correctly
- ✅ Scraper modules can be imported and initialized
- ✅ Analysis and validation modules process sample data
- ✅ Backward compatibility wrappers function correctly
- ✅ Full import chain works without conflicts

## Test Results

See `VALIDATION_REPORT.md` in the project root for detailed test results.
