"""
Course data analyzer for DTU Course Analyzer extension.

This module processes scraped course data, calculates percentiles,
and generates the extension data files.
"""

import json
from pathlib import Path
import sys
from typing import Dict, List, Any, Optional, Tuple

# Import from our modules
from ..config import config
from .course_history_reviews import REVIEW_SHEET_OVERRIDES
from ..utils.logger import setup_logger

logger = setup_logger('analyzer', 'analyzer.log')

RESULT_ALIASES = {
    'bestået': 'passed', 'passed': 'passed',
    'ikkebestået': 'not_passed', 'notpassed': 'not_passed',
    'godkendt': 'approved', 'approved': 'approved',
    'ikkegodkendt': 'not_approved', 'notapproved': 'not_approved',
    'ejmødt': 'absent', 'absent': 'absent',
    'syg': 'sick', 'sick': 'sick',
}


def extract_grade_results(sheet: dict) -> tuple[dict, str]:
    """Preserve categorical outcomes as well as the seven-point grade scale."""
    results = {}
    for key, value in sheet.items():
        normalized = ''.join(key.split()).lower()
        category = RESULT_ALIASES.get(normalized)
        if key in {'-3', '00', '02', '4', '7', '10', '12'}:
            results[key] = value
        elif category:
            results[category] = value
    binary = any(key in results for key in ('passed', 'not_passed', 'approved', 'not_approved'))
    numeric = False
    for key in ('-3', '00', '02', '4', '7', '10', '12'):
        try:
            numeric = numeric or float(results.get(key, 0) or 0) > 0
        except (ValueError, TypeError):
            continue
    def positive(key):
        try:
            return float(results.get(key, 0) or 0) > 0
        except (ValueError, TypeError):
            return False
    positive_binary = any(positive(key) for key in ('passed', 'not_passed', 'approved', 'not_approved'))
    scale = ('mixed' if numeric and positive_binary else 'seven_point' if numeric
             else 'pass_fail' if binary else 'seven_point')
    return results, scale


def calcScore(dic: dict, bestOptionFirst: bool) -> float:
    """
    Calculate weighted score from survey responses.

    Args:
        dic: Dictionary of question responses
        bestOptionFirst: True if higher response index = worse

    Returns:
        Weighted average score (1-5 scale)
    """
    score = 0
    total_votes = 0

    for id, votes in dic.items():
        if id == "question":
            continue
        try:
            vote_count = int(votes)
            option_id = int(id)
            if bestOptionFirst:
                score += (5 - option_id) * vote_count
            else:
                score += (1 + option_id) * vote_count
            total_votes += vote_count
        except (ValueError, TypeError) as e:
            logger.debug(f"Could not parse vote data: {id}={votes}, error: {e}")
            continue

    if total_votes == 0:
        raise ValueError("No valid votes found")

    return score / total_votes


def select_best_sheet(sheets: list) -> dict | None:
    """
    Select the most representative data sheet from multiple semesters.

    Prefers sheets with more participants, but also considers
    minimum sample sizes.

    Args:
        sheets: List of semester data sheets

    Returns:
        Best sheet, or None if no valid sheet found
    """
    if not sheets:
        return None

    sheet = sheets[0]

    # If there's a second sheet with significantly more participants, use it
    if len(sheets) >= 2:
        if sheets[1]["participants"] > sheets[0]["participants"] * 2 or sheets[0]["participants"] < 5:
            sheet = sheets[1]

    # Require minimum sample size
    if sheet.get("participants", 0) < 5:
        return None

    return sheet


def insertPercentile(lst: List[List], tag: str, db: Dict) -> List[List]:
    """
    Calculate and insert percentile rankings for a metric.

    Modifies the provided `db` dictionary with percentile values.

    Args:
        lst: List of [courseN, value] pairs
        tag: Key name for storing percentile in db
        db: Database dictionary to update

    Returns:
        The modified list with percentile values appended
    """
    if not lst:
        logger.warning(f"No data to calculate percentiles for '{tag}'")
        return lst

    # Sort by course number first (tie-breaker), then by value
    lst.sort(key=lambda x: x[0], reverse=True)
    lst.sort(key=lambda x: x[1])

    # Assign rank indices (same value = same rank)
    prev_val = None
    index = -1
    for course in lst:
        val = course[1]
        if val != prev_val:
            index += 1
        course.append(index)
        prev_val = val

    # Calculate percentiles
    max_index = index if index > 0 else 1  # Avoid division by zero
    for course in lst:
        percentile = round(100 * course[2] / max_index, 1)
        course.append(percentile)
        db[course[0]][tag] = percentile

    logger.info(f"Calculated {tag} percentiles for {len(lst)} courses")
    return lst


def process_courses(courseDic: Dict) -> Dict:
    """
    Process raw course data into analyzed database.

    Args:
        courseDic: Raw scraped course data

    Returns:
        Processed database with percentiles and metrics
    """
    db = {}
    # Collection lists for percentile calculation
    pass_percentages = []
    workloads = []
    qualityscores = []
    avg = []

    # Process each course
    for courseN, course in courseDic.items():
        logger.debug(f"Processing course: {courseN}")
        db[courseN] = {}
        db_sheet = db[courseN]

        for categoryN, sheets in course.items():
            if categoryN == "name":
                db_sheet["name"] = sheets
                continue
            if categoryN == "name_en":
                db_sheet["name_en"] = sheets
                continue

            sheet = select_best_sheet(sheets)
            pinned = REVIEW_SHEET_OVERRIDES.get(courseN) if categoryN == "reviews" else None
            if pinned:
                # A reviewed evaluation that is no longer collected falls back to selection.
                sheet = next((s for s in sheets if s.get("url", "").rstrip("/").endswith(pinned)), sheet)
            if sheet is None:
                continue

            if categoryN == "grades":
                # Extract pass percentage (required)
                if "pass_percentage" not in sheet:
                    logger.debug(f"Course {courseN}: No pass_percentage in grades")
                    continue

                db_sheet["passpercent"] = sheet["pass_percentage"]
                pass_percentages.append([courseN, sheet["pass_percentage"]])

                db_sheet["grades"], db_sheet["grading_scale"] = extract_grade_results(sheet)
                if "timestamp" in sheet:
                    db_sheet["grade_period"] = sheet["timestamp"]
                if "url" in sheet:
                    db_sheet["grade_source"] = sheet["url"]

                # Extract average grade (optional)
                if "avg" in sheet and db_sheet["grading_scale"] == "seven_point":
                    try:
                        avg_val = float(sheet["avg"])
                        db_sheet["avg"] = avg_val
                        avg.append([courseN, avg_val])
                    except (ValueError, TypeError) as e:
                        logger.debug(f"Course {courseN}: Invalid avg value: {e}")

                # Extract participants (total course attendees)
                if "participants" in sheet:
                    db_sheet["grade_participants"] = sheet["participants"]

            elif categoryN == "reviews":
                # Determine scoring direction
                bestOptionFirst = None
                firstOption = sheet.get("firstOption", "")

                if firstOption == "Helt uenig":
                    bestOptionFirst = False
                elif firstOption == "Helt enig":
                    bestOptionFirst = True
                else:
                    logger.debug(f"Course {courseN}: Unknown firstOption '{firstOption}', skipping reviews")
                    continue

                # Extract participants (people who gave feedback)
                if "participants" in sheet:
                    db_sheet["review_participants"] = sheet["participants"]

                # Calculate workload score (question 2.1)
                if "2.1" in sheet:
                    try:
                        workload_score = calcScore(sheet["2.1"], True)
                        workloads.append([courseN, workload_score])
                    except (ValueError, KeyError) as e:
                        logger.debug(f"Course {courseN}: Could not calculate workload: {e}")

                # Calculate quality score (question 1.1)
                if "1.1" in sheet:
                    try:
                        quality_score = calcScore(sheet["1.1"], bestOptionFirst)
                        qualityscores.append([courseN, quality_score])
                    except (ValueError, KeyError) as e:
                        logger.debug(f"Course {courseN}: Could not calculate quality score: {e}")

    # Calculate all percentiles
    insertPercentile(pass_percentages, "pp", db)
    insertPercentile(avg, "avgp", db)
    insertPercentile(qualityscores, "qualityscore", db)
    insertPercentile(workloads, "workload", db)

    # Calculate lazy score (combination of pass rate and low workload)
    # Build from workloads list instead of iterating all courses in db for efficiency
    lazyscores = []
    for entry in workloads:
        courseN = entry[0]
        if courseN in db and "pp" in db[courseN] and "workload" in db[courseN]:
            lazyscores.append([courseN, db[courseN]['pp'] + db[courseN]['workload']])

    insertPercentile(lazyscores, "lazyscore", db)

    # Remove courses with no data
    empty_keys = [k for k, v in db.items() if not v]
    for k in empty_keys:
        del db[k]

    logger.info(f"Final dataset contains {len(db)} courses with data")
    return db


def write_preview(extension, dataset):
    """Keep local analyses and candidate reviews independent of the production feed."""
    (extension / "db/data.json").write_text(json.dumps(dataset, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (extension / "db/version.json").write_text('{"preview":true}\n')


def generate_extension_data(db: Dict, folder: str):
    """
    Generate extension data file (db/data.json).

    Write a local preview and a formatted copy to data/data.json for debugging.

    Args:
        db: Processed course database
        folder: Target folder for extension files
    """
    extFilename = f'{folder}/db/data.json'

    try:
        write_preview(Path(folder), db)
        logger.info(f"Wrote extension data to {extFilename}")
    except IOError as e:
        logger.error(f"Failed to write extension data: {e}")
        raise

    # Also save as formatted JSON for debugging
    try:
        with open(config.paths.data_json_file, 'w') as outfile:
            json.dump(db, outfile, indent=2)
        logger.info(f"Wrote formatted data to {config.paths.data_json_file}")
    except IOError as e:
        logger.warning(f"Failed to write data.json: {e}")


def main():
    """Main entry point for the analyzer."""
    if len(sys.argv) != 2:
        logger.error(f'Usage: {sys.argv[0]} <extension-folder-name>')
        return 1

    folder = sys.argv[1]

    # Load raw scraped data
    try:
        with open(config.paths.course_data_file) as file:
            courseDic = json.load(file)
        logger.info(f"Loaded {len(courseDic)} courses from {config.paths.course_data_file}")
    except FileNotFoundError:
        logger.error(f"{config.paths.course_data_file} not found. Run scraper.py first.")
        return 1
    except json.JSONDecodeError as e:
        logger.error(f"Invalid JSON in {config.paths.course_data_file}: {e}")
        return 1

    # Process courses and calculate metrics
    db = process_courses(courseDic)

    # Generate output files
    try:
        generate_extension_data(db, folder)
    except IOError as e:
        logger.error(f"Failed to generate output files: {e}")
        return 1

    logger.info("Analysis complete!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
