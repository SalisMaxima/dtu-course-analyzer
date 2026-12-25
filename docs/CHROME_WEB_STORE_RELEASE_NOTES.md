# Chrome Web Store Release Notes

Analyzes courses in the DTU course catalogue and shows you the stats that matter.

Simply install the extension and visit any course page, for example `https://kurser.dtu.dk/course/01005`. A new info box will appear showing:

- Average grade and pass percentage
- Total students and feedback response count
- Workload and Lazyscore based on student evaluations
- Color-coded stats: green is good

**New in Version 2.6.0:**
- Checks GitHub for public course data on installation and about once a day. Downloads a new dataset only when needed.
- Course lookups, searches and comparisons stay on your device. No course URLs or selections are sent to GitHub. As with any download, GitHub receives normal connection information such as your IP address.
- Works offline using the last verified snapshot or the copy included with the extension.

**New in Version 2.5.1:**
- Updated course data (October 2026), including summer 2026 exam results and newly listed courses.

**New in Version 2.5.0:**
- Updated bundled course data with reviewed exam histories.
- Exam selection on course pages to inspect available historical grade distributions.
- Clearer handling of suppressed grades and uncertain exam histories.

**New in Version 2.4.0:**
- Grade distribution histograms on DTU course pages.
- Feedback sample-size confidence labels.
- Persistent side-by-side comparison for up to four courses.

**New in Version 2.2.2:**

- Updated course data for the latest dataset.
- Added participant statistics so students can see how many exam results and evaluation responses each score is based on.
- Improved bilingual course-name support for Danish and English course search.
- Manifest V3 extension package with the updated bundled course database.

Open-source project maintained by DTU students: https://github.com/SalisMaxima/dtu-course-analyzer
