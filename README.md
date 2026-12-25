# DTU Course Analyzer

**Version 2.6.0** - A browser extension that analyzes and scores courses on kurser.dtu.dk with comprehensive grade distributions and course evaluations.

**New in 2.6.0:**
- Automatic daily checks for reviewed course data. Only a changed dataset is downloaded.
- Offline access from the first launch. Course pages read one local record, not the entire database.
- Chrome and Firefox packages built from the same source. See the [privacy policy](docs/PrivacyPolicy.md).

**New in 2.5.1:**
- Updated course data (October 2026), including summer 2026 exam results and newly listed courses

**New in 2.5.0:**
- Updated bundled course data with reviewed exam histories
- Exam selection on course pages to inspect available historical grade distributions
- Clearer handling of suppressed grades and uncertain exam histories
- Reviewed course-data updates with separate candidate generation and promotion

**New in 2.4.0:**
- Compact grade histograms and feedback sample-size confidence labels on course pages
- Persistent side-by-side comparison for up to four courses
- Add or remove comparison courses from DTU course pages or the extension database

**New in 2.2.2:**
- Updated course data for the latest dataset
- Manifest V3 extension package with the updated bundled course database

**New in 2.2.0:**
- **Participant Statistics**: Shows total students enrolled and feedback response counts
- Helps assess reliability of course ratings and workload scores
- Displays as "Students/Feedback count: 576/327" in course info box and table

**Version 2.1.1:**
- Bilingual support: Toggle between Danish and English course names
- Updated data from 2024-2025 academic year
- 1,418 courses with 94.3% Danish name translations

The extension is provided as is, with no guarantee nor responsibility for its stability and correctness. For more info, see the license.


## Installation

### Chrome
Install from the [Chrome Web Store](https://chromewebstore.google.com/detail/dtu-course-analyzer/bimhgdngikcnelkhjindmdghndfmdcde)

### Firefox
Install from [Firefox Add-ons](https://addons.mozilla.org/en-US/firefox/addon/dtu-course-analyzer/)

An alternative Firefox version is also available [here](https://addons.mozilla.org/en-US/firefox/addon/dtu-course-analyzer-2023).

### Manual Installation (Chrome/Edge)
1. Download the latest release from GitHub
2. In Chrome/Edge, go to: `chrome://extensions/` or `edge://extensions/`
3. Enable "Developer mode"
4. Click "Load unpacked" and select the `extension` folder


## Features

**Bilingual Support:**
- Toggle between Danish and English course names
- Language preference saved in browser storage

**Participant Statistics:**
- **Grade Participants**: Number of students represented in the grade distribution
- **Feedback Responses**: Number of students represented in the evaluation data
- Sample-size confidence labels help qualify feedback-based metrics
- The two participant counts may cover different periods and are not used to calculate a response rate

**Grade Insights:**
- Compact distribution of grades from -3 through 12 on each course page
- Feedback confidence labels based on the number of responses
- Confidence describes sample size only; it is not a survey response rate

**Course Comparison:**
- Compare up to four courses side by side
- Selections persist locally and stay synchronized across extension tabs
- Compare grades, pass rate, rating, workload, lazy score, and participant counts

**Metrics Calculated:**
All metrics are calculated based on historical data (higher is better):
- **Average grade**: Mean grade across all exam instances
- **Average grade percentile**: All courses ranked by average grade
- **Percent passed**: Ratio of exam attendees who passed
- **Course rating percentile**: Ranked by "Overall I think the course is good" from reviews
- **Workscore percentile**: Ranked by workload question (5 ECTS = 9h/week)
- **Lazyscore**: Average percentile of pass rate and workload - a metric for how much beer one can drink during a semester and still get decent grades 🍺

## Data Gathering and Analysis

Data is gathered through an automated pipeline:
1. **Authentication**: Playwright-based ADFS login to kurser.dtu.dk
2. **Course Discovery**: Fetches complete list of DTU course numbers
3. **Scraping**: Async scraper collects grade distributions and evaluations (both Danish and English)
4. **Validation**: Ensures data integrity and structure
5. **Analysis**: Calculates percentiles and statistics, generates extension data files

The scraper uses `aiohttp` with controlled concurrency to avoid rate limiting while maintaining performance.

# Development

## Setup
```bash
# Install Python dependencies
pip install -r requirements.txt

# Install Playwright browsers
playwright install chromium
```

## Data Pipeline

### 1. Authentication
Set environment variables and authenticate:
```bash
export DTU_USERNAME="your_dtu_username"
export DTU_PASSWORD="your_dtu_password"
python auth.py
```

This creates `secret.txt` with the session cookie.

### 2. Update Course List
```bash
python getCourseNumbers.py
```

### 3. Run Scraper
```bash
# Production scraper (async, faster)
python scraper_async.py

# Alternative (threaded, fallback)
python scraper.py
```

### 4. Validate Data
```bash
python validator.py coursedic.json
```

### 5. Preview or publish data

For a local analysis only, run `dtu-analyze` against a **copy** of `extension/`.
It replaces `db/data.json` and marks that copy as an offline preview. Do not
commit previews or submit them to the stores.

For production, follow [review and promotion](docs/promoting-course-data.md).
The browser checks the public version on installation and about once a day
while running, catching up after a missed check at startup. It uses the
last verified local snapshot while checking. Reload an open course or
database page to see an update. The database footer identifies the snapshot.

## Chrome and Firefox store releases

Use a clean checkout of `master` after the reviewed feed has been published.
For a code release, bump `extension/manifest.json` and update the
[listing notes](docs/CHROME_WEB_STORE_RELEASE_NOTES.md). From the repository
root with Python 3.10+ and Node 20+:

```bash
node --test tests/
PYTHONPATH=src python -m dtu_analyzer.scripts.build_extensions
```

Upload the matching `dist/dtu-course-analyzer-{chrome,firefox}-VERSION.zip`
to the Chrome Developer Dashboard or Firefox Add-ons. Confirm the Firefox
listing's add-on ID matches the existing submission before uploading.
There is no minification, generated JavaScript, or third-party runtime.
Provide the source commit and the build command above to reviewers.

Both listings should disclose automatic public downloads and link to the
[privacy policy](docs/PrivacyPolicy.md). The single purpose is showing and
comparing DTU course statistics. `storage` saves comparisons and the next
check time; `alarms` runs checks without polling open tabs. The content script
matches only HTTPS DTU course pages. No broad host access is requested.
The update host serves public CORS responses; the extension never downloads
logic. Firefox desktop 140+ uses the built-in no-data-collection declaration.
 
## Testing

The manual [Test Exam Classification workflow](.github/workflows/probe-exam-classification.yml)
collects schedule and histogram evidence, with a proposed primary exam, resits,
and unresolved cases for every course. See the
[diagnostic guide](docs/exam-classification-diagnostic.md) for running and reviewing it.

```bash
# Run all tests
pytest -v

# Run validator on scraped data
python validator.py coursedic.json
```

## Debugging Extension

### Chrome/Edge
1. Open `chrome://extensions/` or `edge://extensions/`
2. Enable "Developer mode" (upper right corner)
3. Click "Load unpacked"
4. Select the `extension` directory

### Firefox
Build the packages as above. In `about:debugging#/runtime/this-firefox`,
choose **Load Temporary Add-on** and select the Firefox ZIP. Grant access
to `kurser.dtu.dk` if prompted. The `source-code/` directory is a historical
submission mirror, not the current build input.
