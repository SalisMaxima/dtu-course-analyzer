"""
Async version of the DTU Course Analyzer scraper.

Uses aiohttp for concurrent HTTP requests, providing significant speedup
over the threaded version for I/O-bound operations.

Usage: python -m dtu_analyzer.scrapers.async_scraper
"""

import asyncio
import os
import random
import time
import aiohttp
import json
from urllib.parse import urljoin, urlparse, urlsplit, urlunsplit, parse_qsl, urlencode
from bs4 import BeautifulSoup
from tqdm.asyncio import tqdm

# Import from our modules
from ..config import config
from ..auth.session import (
    AuthStateError,
    cookie_dict,
    host_scoped_aiohttp_cookie_jar,
    load_auth_state,
    session_user_agent,
)
from ..utils.logger import get_scraper_logger
from ..parsers.grade_parser import parse_grades
from ..parsers.review_parser import parse_reviews
from ..parsers.base import parse_html

# Configuration from centralized config
MAX_CONCURRENT = config.scraper.max_concurrent
TIMEOUT = config.scraper.timeout
BASE_URL = config.scraper.base_url
REQUEST_DELAY_MIN = config.scraper.request_delay_min
REQUEST_DELAY_MAX = config.scraper.request_delay_max
MAX_RETRIES = config.scraper.max_retries
BACKOFF_BASE = config.scraper.backoff_base

# HTTP statuses worth retrying with backoff (rate limiting / transient errors)
RETRY_STATUSES = {429, 500, 502, 503, 504}

# Save a checkpoint after this many completed courses
CHECKPOINT_EVERY = 100

logger = get_scraper_logger()

# Global flags so any task can signal a fatal condition to the main loop
timeout_occurred = False
timeout_url = None
auth_failed = False

# Global pacing gate: enforces a jittered minimum spacing between request
# starts so traffic never bursts, regardless of concurrency
_last_request_time = 0.0
_pace_lock: asyncio.Lock | None = None


class TimeoutException(Exception):
    """Raised when a request times out."""
    pass


def normalize_url(href: str) -> str:
    """
    Make a scraped href absolute and normalize schemes per DTU host.

    Course and evaluation pages are fetched over https so session cookies never
    travel over cleartext. Grade histograms on karakterer.dtu.dk are kept on
    http because that host is historically canonicalized that way in project
    data and update checks.
    """
    url = urljoin(f"{BASE_URL}/", href.strip())
    parsed = urlparse(url)
    host = parsed.netloc.lower()

    if host == "karakterer.dtu.dk":
        return "http://" + url.split("://", 1)[1]
    if url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    return url


def is_login_page(html: str | None, final_url: str) -> bool:
    """
    Detect an ADFS/login page served with HTTP 200 (expired session).

    DTU does not return 401/403 when the session cookie expires - it
    redirects to the ADFS login form, which would otherwise be parsed as
    "no data" and silently skipped for every remaining course.
    """
    url_lower = (final_url or "").lower()
    if "adfs" in url_lower or "/login" in url_lower or "sts." in url_lower:
        return True
    if "/_verify" in url_lower:
        return True
    if html:
        head = html[:5000]
        if 'id="userNameInput"' in head or 'name="UserName"' in head:
            return True
        head_lower = head.lower()
        if "verify you are human" in head_lower or "bekr\u00e6ft, at du er et menneske" in head_lower:
            return True
    return False


def retry_delay(attempt: int, retry_after: str | None = None) -> float:
    """Exponential backoff delay, honoring a numeric Retry-After header."""
    if retry_after:
        try:
            return max(float(retry_after), 1.0)
        except ValueError:
            pass
    return BACKOFF_BASE ** (attempt + 1)


async def pace_request():
    """
    Wait so consecutive request starts are spaced by a random jitter.

    A shared lock makes the spacing global across all concurrent tasks,
    which keeps the traffic profile smooth and human-paced.
    """
    global _last_request_time, _pace_lock
    if _pace_lock is None:
        _pace_lock = asyncio.Lock()
    async with _pace_lock:
        spacing = random.uniform(REQUEST_DELAY_MIN, REQUEST_DELAY_MAX)
        wait = _last_request_time + spacing - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        _last_request_time = time.monotonic()


def course_wrapper_url(html: str, url: str) -> str | None:
    """Recognize only DTU's known same-course forceLogin wrapper."""
    current = urlsplit(url)
    if current.hostname != 'kurser.dtu.dk':
        return None
    for frame in BeautifulSoup(html, 'lxml').find_all('iframe', src=True):
        target = urlsplit(urljoin(url, frame['src']))
        query = dict(parse_qsl(target.query))
        if (target.hostname == current.hostname and target.path == current.path
                and query.get('forceLogin', '').lower() == 'true'):
            lang = dict(parse_qsl(current.query)).get('lang')
            if lang:
                query['lang'] = lang
            return urlunsplit(('https', current.hostname, target.path, urlencode(query), ''))
    return None


class _AuthenticationResponse(ValueError):
    """A login page or wrapper is not course/evaluation content."""


async def fetch_url(session: aiohttp.ClientSession, url: str) -> str | None:
    """Retry an unexpected authentication response once at the original URL.

    The authentication budget is separate from transient HTTP/network retries.
    Never submit a login form or parse a wrapper as an empty results page.
    """
    global auth_failed
    for login_attempt in range(2):
        try:
            return await _fetch_url(session, url)
        except _AuthenticationResponse:
            if login_attempt:
                auth_failed = True
                logger.error("Authentication response persisted after retry; stopping collection")
                return None
            logger.warning("Unexpected authentication response; retrying original URL once")
            await asyncio.sleep(2)


async def _fetch_url(session: aiohttp.ClientSession, url: str) -> str | None:
    """
    Fetch a URL asynchronously and return HTML content.

    Retries with exponential backoff on timeouts, 429 and 5xx responses.
    Raises _AuthenticationResponse for login pages/wrappers, for the caller's
    independent bounded retry policy.

    Args:
        session: aiohttp ClientSession
        url: The URL to fetch

    Returns:
        HTML content as string, or None on failure

    Raises:
        TimeoutException: If the request still times out after all retries
    """
    global timeout_occurred, timeout_url, auth_failed

    for attempt in range(MAX_RETRIES + 1):
        # Stop queuing requests once another task hit a fatal condition
        if timeout_occurred or auth_failed:
            return None

        await pace_request()

        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=TIMEOUT)) as response:
                if response.status == 200:
                    html = await response.text()
                    if (is_login_page(html, str(response.url))
                            or BeautifulSoup(html, "lxml").select_one('input[type="password"]')
                            or course_wrapper_url(html, str(response.url))):
                        raise _AuthenticationResponse()
                    return html

                if response.status in RETRY_STATUSES and attempt < MAX_RETRIES:
                    delay = retry_delay(attempt, response.headers.get("Retry-After"))
                    logger.warning(
                        f"HTTP {response.status} for {url}, retrying in {delay:.0f}s "
                        f"(attempt {attempt + 1}/{MAX_RETRIES})"
                    )
                    await asyncio.sleep(delay)
                    continue

                logger.warning(f"HTTP {response.status} for {url}")
                return None
        except asyncio.TimeoutError:
            if attempt < MAX_RETRIES:
                delay = retry_delay(attempt)
                logger.warning(
                    f"Timeout for {url}, retrying in {delay:.0f}s "
                    f"(attempt {attempt + 1}/{MAX_RETRIES})"
                )
                await asyncio.sleep(delay)
                continue
            timeout_occurred = True
            timeout_url = url
            logger.error(f"TIMEOUT after {MAX_RETRIES} retries: {url}")
            raise TimeoutException(f"Timeout fetching {url}")
        except aiohttp.ClientError as e:
            if attempt < MAX_RETRIES:
                delay = retry_delay(attempt)
                logger.warning(f"Client error for {url}: {e}, retrying in {delay:.0f}s")
                await asyncio.sleep(delay)
                continue
            logger.warning(f"Client error for {url}: {e}")
            return None
        except _AuthenticationResponse:
            raise
        except Exception as e:
            logger.error(f"Request failed for {url}: {e}")
            return None
    return None


def parse_course_name(html: str, courseN: str, lang: str = "da") -> str | None:
    """
    Parse course name from HTML content.

    Args:
        html: HTML content of course page
        courseN: Course number for logging
        lang: Language code for logging

    Returns:
        Course name string, or None on failure
    """
    try:
        soup = BeautifulSoup(html, "lxml")  # Use fast C-based parser (5-10x faster than html.parser)
        h2_tags = soup.find_all('h2')
        if h2_tags:
            content = h2_tags[0].get_text().strip()
            parts = content.split(" ", 1)
            return parts[1] if len(parts) > 1 else content
    except (IndexError, AttributeError) as e:
        logger.debug(f"Could not extract {lang} name for {courseN}: {e}")
    return None


def merge_course_data(previous: dict, retry: dict, links: dict) -> dict:
    """
    Combine two collections of one course without losing either's records.

    Grade and evaluation records are keyed by source URL and kept in
    overview-page order (newest first), which select_best_sheet relies on.
    Fields the retry did not collect, such as names, are kept.
    """
    merged = {**previous, **retry}
    for key in ("grades", "reviews"):
        records = {r["url"]: r for r in previous.get(key, [])}
        records.update((r["url"], r) for r in retry.get(key, []))
        order = [u for u in links[key] if u in records] + [u for u in records if u not in links[key]]
        if order:
            merged[key] = [records[u] for u in order]
    return merged


async def process_single_course(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    courseN: str
) -> tuple | None:
    """
    Process a single course asynchronously: fetch and extract all data.

    Args:
        session: aiohttp ClientSession
        semaphore: Semaphore to limit concurrent course processing
        courseN: 5-digit course number

    Returns:
        Tuple of (courseN, data, links, failed), or None when the course
        could not be collected (overview page unavailable or an error).
        links maps "grades" and "reviews" to the URLs the overview page
        lists, newest first, so callers can judge and merge partial results.
        failed lists linked pages that could not be downloaded, as opposed
        to pages the parsers skip. data is empty for a course with nothing
        to collect.
    """
    async with semaphore:
        try:
            # Fetch main course page to get links
            overview_html = await fetch_url(session, f"{BASE_URL}/course/{courseN}/info")
            if not overview_html:
                logger.debug(f"Could not fetch overview for {courseN}")
                return None

            # Parse links from overview page
            soup = BeautifulSoup(overview_html, "lxml")
            review_links = []
            grade_links = []

            for link in soup.find_all('a'):
                href = link.get('href')
                if not href:
                    continue
                # Normalize: absolute URL, https-only (cookie must stay encrypted)
                if "evaluering" in href:
                    review_links.append(normalize_url(href))
                elif "karakterer" in href:
                    grade_links.append(normalize_url(href))

            # Fetch all grade and review pages concurrently
            grade_tasks = [fetch_url(session, url) for url in grade_links]
            review_tasks = [fetch_url(session, url) for url in review_links]

            # Also fetch course names (Danish and English) concurrently
            # Must explicitly set lang parameter - default may be English
            name_da_task = fetch_url(session, f"{BASE_URL}/course/{courseN}?lang=da-DK")
            name_en_task = fetch_url(session, f"{BASE_URL}/course/{courseN}?lang=en-GB")

            # Await all tasks
            all_results = await asyncio.gather(
                *grade_tasks,
                *review_tasks,
                name_da_task,
                name_en_task,
                return_exceptions=True
            )

            # Split results
            num_grades = len(grade_links)
            num_reviews = len(review_links)

            grade_htmls = all_results[:num_grades]
            review_htmls = all_results[num_grades:num_grades + num_reviews]
            name_da_html = all_results[-2]
            name_en_html = all_results[-1]

            # Parse grades
            crawl = {}
            grades_list = []
            for html, url in zip(grade_htmls, grade_links):
                if html and not isinstance(html, Exception):
                    data = parse_grades(html, url)
                    if data:
                        data["url"] = url
                        grades_list.append(data)

            if grades_list:
                crawl["grades"] = grades_list

            # Parse reviews
            reviews_list = []
            for html, url in zip(review_htmls, review_links):
                if html and not isinstance(html, Exception):
                    data = parse_reviews(html, url)
                    if data:
                        data["url"] = url
                        reviews_list.append(data)

            if reviews_list:
                crawl["reviews"] = reviews_list

            links = {"grades": grade_links, "reviews": review_links}
            failed = [url for html, url in zip([*grade_htmls, *review_htmls], [*grade_links, *review_links])
                      if not html or isinstance(html, Exception)]
            if not crawl:
                logger.debug(f"No data found for course {courseN}")
                return (courseN, {}, links, failed)

            # Parse course names
            if name_da_html and not isinstance(name_da_html, Exception):
                name_da = parse_course_name(name_da_html, courseN, "da")
                if name_da:
                    crawl["name"] = name_da

            if name_en_html and not isinstance(name_en_html, Exception):
                name_en = parse_course_name(name_en_html, courseN, "en")
                if name_en:
                    crawl["name_en"] = name_en

            return (courseN, crawl, links, failed)

        except Exception as e:
            logger.error(f"Error processing course {courseN}: {e}")
            return None


async def main_async():
    """Async main entry point for the scraper."""
    start_time = time.time()

    # Load Course Numbers
    try:
        with open(config.paths.course_numbers_file, 'r') as file:
            courses = file.read().split(",")
        logger.info(f"Loaded {len(courses)} course numbers from {config.paths.course_numbers_file}")
    except FileNotFoundError:
        logger.error(f"{config.paths.course_numbers_file} not found. Run getCourseNumbers.py first.")
        return 1

    # Load Session State (legacy raw cookie or full auth-state bundle)
    try:
        state = load_auth_state(config.paths.secret_file)
        logger.info(f"Session state loaded from {config.paths.secret_file}")
    except FileNotFoundError:
        logger.error(f"{config.paths.secret_file} not found. Run auth.py first.")
        return 1
    except AuthStateError as exc:
        logger.error(f"Invalid session state in {config.paths.secret_file}: {exc}")
        return 1

    # Checkpoint/resume: a failed run keeps its progress so it never has to
    # re-request everything (less load on DTU, less flagging risk)
    partial_file = config.paths.course_data_file.with_name("coursedic.partial.json")
    courseDic = {}
    # Courses missing linked evaluations or with grade pages that failed to download
    incomplete = set()
    # Courses whose latest attempt could not be collected at all
    uncollected = set()
    if os.getenv("RESUME", "0") == "1" and partial_file.exists():
        try:
            with open(partial_file, 'r') as file:
                courseDic = json.load(file)
            total_before = len(courses)
            courses = [c for c in courses if c not in courseDic]
            logger.info(
                f"Resuming: {len(courseDic)} courses already scraped, "
                f"{len(courses)} of {total_before} remaining"
            )
        except (IOError, json.JSONDecodeError) as e:
            logger.warning(f"Could not load checkpoint, starting fresh: {e}")
            courseDic = {}

    def save_checkpoint():
        # RESUME skips every checkpointed course, so incomplete ones are left
        # out to be collected again rather than kept as if they were done
        checkpoint = {c: d for c, d in courseDic.items() if c not in incomplete}
        try:
            with open(partial_file, 'w') as outfile:
                json.dump(checkpoint, outfile)
            logger.info(f"Checkpoint: {len(checkpoint)} courses saved to {partial_file}")
        except IOError as e:
            logger.warning(f"Failed to write checkpoint: {e}")

    # Create semaphore to limit concurrent requests
    semaphore = asyncio.Semaphore(MAX_CONCURRENT)

    if not cookie_dict(state):
        logger.error(f"Session state in {config.paths.secret_file} has no kurser.dtu.dk cookies")
        return 1

    # Configure aiohttp session with host-only, secure cookies
    connector = aiohttp.TCPConnector(limit=MAX_CONCURRENT, limit_per_host=MAX_CONCURRENT)
    cookie_jar = host_scoped_aiohttp_cookie_jar(state)
    headers = {
        'User-Agent': session_user_agent(state),
        'Accept-Encoding': 'gzip, deflate'  # Request compressed responses (30-50% bandwidth reduction)
    }

    logger.info(f"Starting async scrape of {len(courses)} courses with {MAX_CONCURRENT} concurrent requests...")

    async with aiohttp.ClientSession(connector=connector, cookie_jar=cookie_jar, headers=headers) as session:
        async def run_pass(pass_courses):
            """Collect pass_courses into courseDic; return an exit code on a fatal error."""
            # Real tasks so they can be cancelled on abort
            tasks = [asyncio.ensure_future(process_single_course(session, semaphore, c)) for c in pass_courses]

            def cancel_pending():
                for task in tasks:
                    if not task.done():
                        task.cancel()

            completed = 0
            uncollected.update(pass_courses)
            try:
                for coro in tqdm.as_completed(tasks, total=len(pass_courses)):
                    # First record the completed task yielded by as_completed. A
                    # fatal flag may have been set concurrently by another task,
                    # but this result is already available and should be included
                    # in the checkpoint before aborting.
                    result = await coro
                    completed += 1
                    if result:
                        c_num, c_data, links, failed = result
                        uncollected.discard(c_num)
                        # A retry adds to what an earlier pass collected
                        c_data = merge_course_data(courseDic.get(c_num, {}), c_data, links)
                        if c_data:
                            courseDic[c_num] = c_data
                        # Every evaluation is required. Grade pages the parsers skip are
                        # normal, so only grade pages that failed to download count.
                        have = {r["url"] for key in ("grades", "reviews") for r in c_data.get(key, [])}
                        missing = (set(links["reviews"]) | set(failed)) - have
                        if missing:
                            incomplete.add(c_num)
                            logger.warning(f"Missing {len(missing)} grade or evaluation pages for {c_num}")
                        else:
                            incomplete.discard(c_num)
                    if completed % CHECKPOINT_EVERY == 0:
                        save_checkpoint()

                    # Then stop if another task signaled a fatal condition.
                    if timeout_occurred:
                        logger.error(f"Stopping due to timeout on: {timeout_url}")
                        logger.error("FAILED: Server is rate-limiting or overloaded. Try reducing MAX_CONCURRENT.")
                        cancel_pending()
                        save_checkpoint()
                        logger.error("Partial progress saved. Re-run with RESUME=1 to continue.")
                        return 1
                    if auth_failed:
                        logger.error("FAILED: Session expired. Re-run dtu-auth, then RESUME=1 to continue.")
                        cancel_pending()
                        save_checkpoint()
                        return 1
            except TimeoutException as e:
                logger.error(f"FAILED: {e}")
                logger.error("Server is rate-limiting or overloaded. Try reducing MAX_CONCURRENT.")
                cancel_pending()
                save_checkpoint()
                logger.error("Partial progress saved. Re-run with RESUME=1 to continue.")
                return 1
            except (asyncio.CancelledError, KeyboardInterrupt):
                logger.warning("Scrape cancelled. Saving checkpoint.")
                cancel_pending()
                save_checkpoint()
                logger.error("Partial progress saved. Re-run with RESUME=1 to continue.")
                return 1
            except Exception as e:
                cancel_pending()
                save_checkpoint()
                if timeout_occurred:
                    logger.error(f"FAILED: Timeout occurred on {timeout_url}")
                    logger.error("Server is rate-limiting or overloaded. Try reducing MAX_CONCURRENT.")
                    return 1
                logger.error(f"Task failed: {e}")
                logger.error("Partial progress saved. Re-run with RESUME=1 to continue.")
                return 1
            return None

        exit_code = await run_pass(courses)
        if exit_code is not None:
            return exit_code

        # A transient network error can drop a course or some of its pages, and
        # one such gap blocks publication of the whole run. Retry those courses
        # once at the end, when the glitch has passed. This also re-requests
        # courses that genuinely have no data, in case one only looked empty.
        retry = [c for c in courses if c not in courseDic or c in incomplete]
        if retry:
            logger.info(f"Retrying {len(retry)} courses without complete data")
            exit_code = await run_pass(retry)
            if exit_code is not None:
                return exit_code
            for c in retry:
                if c in uncollected or c in incomplete:
                    logger.warning(f"No complete data for {c} after retry")

    # Flags may have been set by the last tasks after the loop drained
    if timeout_occurred or auth_failed:
        save_checkpoint()
        logger.error("FAILED near the end of the run. Partial progress saved; re-run with RESUME=1.")
        return 1

    logger.info(f"Scraping finished. Found data for {len(courseDic)} courses.")

    # Save data
    with open(config.paths.course_data_file, 'w') as outfile:
        json.dump(courseDic, outfile)

    # Successful complete run - the checkpoint is no longer needed
    try:
        partial_file.unlink(missing_ok=True)
    except IOError as e:
        logger.warning(f"Could not remove checkpoint file: {e}")

    elapsed = time.time() - start_time
    logger.info(f"Done! Data saved to {config.paths.course_data_file} in {elapsed:.1f} seconds.")
    return 0


def main():
    """Sync wrapper for the async main function."""
    return asyncio.run(main_async())


# --- MAIN EXECUTION ---
if __name__ == "__main__":
    exit(main())
