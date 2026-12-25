"""Exercise the packaged background scripts with real IndexedDB and intercepted HTTPS."""

import hashlib
import json
from pathlib import Path
import shutil
from zipfile import ZipFile

from playwright.sync_api import sync_playwright
import pytest

from dtu_analyzer.scripts.build_extensions import build


EXTENSION = Path(__file__).resolve().parents[1] / "extension"
FEED = "https://raw.githubusercontent.com/SalisMaxima/dtu-course-analyzer/master/extension/db/"


def test_store_packages_share_the_same_versioned_runtime(tmp_path):
    build(EXTENSION, tmp_path)
    with ZipFile(next(tmp_path.glob("*-chrome-*.zip"))) as chrome, ZipFile(next(tmp_path.glob("*-firefox-*.zip"))) as firefox:
        assert set(chrome.namelist()) == set(firefox.namelist())
        for name in chrome.namelist():
            if name != "manifest.json":
                assert chrome.read(name) == firefox.read(name) == (EXTENSION / name).read_bytes()
        worker = json.loads(chrome.read("manifest.json"))["background"]["service_worker"]
        manifest = json.loads(firefox.read("manifest.json"))
        scripts = manifest["background"]["scripts"]
        assert scripts[-1] == worker
        assert all(script in firefox.namelist() for script in scripts)
        assert manifest["browser_specific_settings"]["gecko"]["data_collection_permissions"] == {"required": ["none"]}


@pytest.fixture
def browser_page():
    with sync_playwright() as playwright:
        executable = shutil.which("google-chrome") or playwright.chromium.executable_path
        if not Path(executable).exists():
            pytest.skip("Requires Chrome or Playwright Chromium")
        with playwright.chromium.launch(executable_path=executable) as browser:
            yield browser.new_page()


def test_versioned_updates(browser_page):
    page = browser_page
    requests = []
    bundled_version = (EXTENSION / "db/version.json").read_bytes()
    remote = {"version.json": bundled_version}
    csp = json.loads((EXTENSION / "manifest.json").read_text())["content_security_policy"]["extension_pages"]

    def serve(route):
        url = route.request.url
        if url == "https://extension.test/":
            return route.fulfill(body="<html></html>", content_type="text/html", headers={"Content-Security-Policy": csp})
        if url.startswith("https://extension.test/"):
            return route.fulfill(path=EXTENSION / url.removeprefix("https://extension.test/"))
        assert url.startswith(FEED)
        assert route.request.method == "GET" and "referer" not in route.request.headers
        file = url.removeprefix(FEED)
        requests.append(file)
        if file not in remote:
            return route.abort()
        return route.fulfill(body=remote[file], headers={"Access-Control-Allow-Origin": "*"})

    def start():
        page.goto("https://extension.test/")
        page.evaluate("""() => {
            const event = {addListener() {}};
            const saved = {};
            const listeners = [];
            Object.assign(window.chrome, {
                runtime: {getURL: path => location.origin + '/' + path,
                          onInstalled: event, onStartup: event,
                          onMessage: {addListener: listener => listeners.push(listener)},
                          sendMessage: (msg, reply) => {
                              if (!listeners.some(fn => fn(msg, {}, reply))) throw Error('Unhandled message');
                          }},
                action: {onClicked: event},
                alarms: {onAlarm: event, create(name, options) {window.alarm = options; window.alarmCreates = (window.alarmCreates || 0) + 1;}},
                storage: {local: {get: () => saved, set: values => Object.assign(saved, values)}}
            });
        }""")
        for script in ["js/course-utils.js", "js/dataset.js", "js/course-data.js", "background.js"]:
            page.add_script_tag(url="/" + script)

    def publish(data):
        payload = json.dumps(data).encode()
        remote["data.json"] = payload
        remote["version.json"] = json.dumps({
            "schema": 1, "courses": len(data), "sha256": hashlib.sha256(payload).hexdigest(),
        }).encode()

    page.route("**/*", serve)
    start()
    page.evaluate("Promise.all([scheduleUpdates(), scheduleUpdates()])")
    assert page.evaluate("window.alarmCreates") == 1
    page.evaluate("scheduleUpdates()")
    assert page.evaluate("alarm.periodInMinutes") == 1440
    assert requests == ["version.json"]
    original = page.evaluate("DTUAnalyzer.request({type:'getCourse', courseId:'01001'})")["data"]
    updated = {**original, "name_en": "Updated course"}
    publish({"01001": updated})
    requests.clear()
    page.evaluate("Promise.all([DTUCourseData.update(), DTUCourseData.update()])")
    assert requests == ["version.json", "data.json"]
    assert page.evaluate("DTUCourseData.lookup('01020')")["data"] is None
    table = page.evaluate("DTUAnalyzer.request({type:'getCourseTable'})")
    assert table["data"]["01001"]["name_en"] == updated["name_en"]
    assert "exam_history" not in table["data"]["01001"]

    start()  # Worker restart: use the committed snapshot, not the bundle.
    requests.clear()
    assert page.evaluate("DTUCourseData.lookup('01001')")["data"] == updated
    assert not requests
    page.evaluate("DTUCourseData.update()")
    assert requests == ["version.json"]

    rejected = "DTUCourseData.update().then(() => 'accepted', e => e.message)"
    publish({"01001": original})
    # Abort after the old records have been cleared but before the new version commits.
    page.evaluate("""() => {
        const put = IDBObjectStore.prototype.put;
        IDBObjectStore.prototype.put = function(value, key) {
            const result = put.call(this, value, key);
            if (key === 'version') {
                IDBObjectStore.prototype.put = put;
                this.transaction.abort();
            }
            return result;
        };
    }""")
    assert "aborted" in page.evaluate(rejected)
    assert page.evaluate("DTUCourseData.lookup()") == table
    remote["data.json"] = b"{}"
    assert "checksum" in page.evaluate(rejected)
    original["exam_history"][0]["grade_source"] = "https://example.org/"
    publish({"01001": original})
    assert "Invalid course" in page.evaluate(rejected)
    remote["version.json"] = b"x" * 1025
    assert "too large" in page.evaluate(rejected)
    remote["version.json"] = b'{"schema":2}'
    assert "Invalid upstream version" in page.evaluate(rejected)
    remote.clear()
    assert "fetch" in page.evaluate(rejected).lower()
    assert page.evaluate("DTUCourseData.lookup()") == table

    # Rolling back to the bundled hash must not fetch the payload either.
    remote["version.json"] = bundled_version
    requests.clear()
    page.evaluate("DTUCourseData.update()")
    assert requests == ["version.json"]
    assert page.evaluate("DTUCourseData.lookup('01001')")["data"]["name_en"] == original["name_en"]
