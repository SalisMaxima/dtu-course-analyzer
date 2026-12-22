# Privacy Policy for DTU Course Analyzer

**Last updated:** December 22, 2026

**DTU Course Analyzer** is an open-source project maintained by DTU students. This policy covers the Chrome and Firefox extensions.

## 1. Data Collection
We do not collect or sell personal information. Browsing history, course URLs, course numbers you view or select, searches, language preferences and DTU login details are never sent to us or to the dataset host by the updater.

## 2. Data Usage
The extension accesses the website `kurser.dtu.dk` solely for the purpose of:
* Reading the course number from the current URL.
* Injecting a statistics table into the webpage based on that course number.

Lookups and comparisons run locally. The extension stores your comparison list, language preference, next update time and a copy of the public course dataset in your browser profile. Clear comparisons in the database or uninstall the extension to remove its local data. The extension is disabled in private windows.

## 3. Third-Party Services
On installation and approximately daily, the extension requests a small public version file from GitHub (`raw.githubusercontent.com`) over HTTPS. It fetches the full public course dataset only if the version differs and the required copy is not already available locally. Requests are independent of the courses you visit. They omit cookies, credentials and the referring page. As with any web request, GitHub receives connection information such as your IP address and standard browser headers, subject to [GitHub's privacy statement](https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement).

There are no analytics, ads, tracking identifiers or telemetry. Following a link to a DTU results page or GitHub opens that site under its own privacy policy.

## 4. Contact & Open Source
If you have questions about this policy, you can contact us via our GitHub repository issues page. As an open-source project, our full source code is available for review:
https://github.com/SalisMaxima/dtu-course-analyzer
