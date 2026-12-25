"""Opt-in live feed checks using temporary installs and preinstalled browsers."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from urllib.parse import unquote
from zipfile import ZipFile

from playwright.sync_api import sync_playwright
import pytest
import requests

from dtu_analyzer.scripts.build_extensions import build


REF = os.environ.get("DTU_TEST_FEED_COMMIT")
pytestmark = pytest.mark.skipif(not REF, reason="Needs a published commit and installed browsers")


def prepare(tmp_path, browser):
    assert re.fullmatch("[0-9a-f]{40}", REF)
    build(output=tmp_path)
    folder = tmp_path / browser
    with ZipFile(next(tmp_path.glob(f"*-{browser}-*.zip"))) as archive:
        archive.extractall(folder)
    # Pin to the PR's public files before merge, retaining the exact host and permissions.
    for name in ("manifest.json", "js/course-data.js"):
        file = folder / name
        file.write_text(file.read_text().replace("/master/extension/db/", f"/{REF}/extension/db/"))
    manifest = json.loads((folder / "manifest.json").read_text())
    assert not manifest.get("host_permissions")
    version = folder / "db/version.json"
    marker = json.loads(version.read_text())
    probe = Path(__file__).with_name("installed_update.js").read_text()
    with (folder / "background.js").open("a") as script:
        script.write("\n" + probe.replace("EXPECTED_DATASET_SHA256", marker["sha256"]))
    # Make the packaged bytes differ without changing the course records.
    data = folder / "db/data.json"
    data.write_bytes(data.read_bytes() + b" ")
    marker["sha256"] = hashlib.sha256(data.read_bytes()).hexdigest()
    version.write_text(json.dumps(marker))
    return folder


@pytest.mark.parametrize("target", ["chrome", "firefox"])
def test_public_cors(tmp_path, target):
    """Exercise the same probes with real public requests from a non-privileged origin."""
    folder = prepare(tmp_path, target)
    csp = json.loads((folder / "manifest.json").read_text())["content_security_policy"]["extension_pages"]
    with sync_playwright() as playwright:
        executable = shutil.which("google-chrome") or playwright.chromium.executable_path
        with playwright.chromium.launch(executable_path=executable) as browser:
            page = browser.new_page()
            page.route("https://extension.test/**", lambda route: route.fulfill(
                path=folder / route.request.url.removeprefix("https://extension.test/")))
            page.route("https://extension.test/", lambda route: route.fulfill(
                body="<html></html>", content_type="text/html", headers={"Content-Security-Policy": csp}))
            page.goto("https://extension.test/")
            page.evaluate("""() => {
                const event = {addListener() {}}, saved = {};
                let alarm, fire;
                Object.assign(chrome, {
                    runtime: {getURL: path => location.origin + '/' + path,
                              onInstalled: {addListener: fn => window.install = fn},
                              onStartup: event, onMessage: event},
                    action: {onClicked: event},
                    tabs: {create: ({url}) => window.result = url},
                    alarms: {onAlarm: {addListener: fn => fire = fn}, get: () => alarm,
                             create(name, opts) {
                                 alarm = opts;
                                 if (!opts.periodInMinutes) setTimeout(() => fire({name}), 100);
                             }},
                    storage: {local: {get: () => saved, set: values => Object.assign(saved, values)}}
                });
            }""")
            for file in ["js/course-utils.js", "js/dataset.js", "js/course-data.js", "background.js"]:
                page.add_script_tag(url="/" + file)
            page.evaluate("install()")
            deadline = time.monotonic() + 75
            while time.monotonic() < deadline:
                result = page.evaluate("window.result")
                if result:
                    assert unquote(result.split("#")[1]) == "passed"
                    return
                page.wait_for_timeout(250)
            pytest.fail("The live CORS probe did not finish")


def test_chromium_background(tmp_path):
    folder = prepare(tmp_path, "chrome")
    executable = shutil.which("chromium-browser") or shutil.which("chromium")
    assert executable, "Install Chromium for unpacked extension testing"
    with sync_playwright() as playwright:
        with playwright.chromium.launch_persistent_context(
            tmp_path / "profile", executable_path=executable, headless=True,
            args=[f"--disable-extensions-except={folder}", f"--load-extension={folder}"],
        ) as context:
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                for page in context.pages:
                    if page.url.startswith("chrome-extension://") and "/db.html#" in page.url:
                        assert unquote(page.url.split("#")[1]) == "passed"
                        return
                context.pages[0].wait_for_timeout(250)
            pytest.fail("No result from the installed Chromium worker")


def test_firefox_background(tmp_path):
    folder = prepare(tmp_path, "firefox")
    package = shutil.make_archive(str(tmp_path / "probe"), "zip", folder)
    # Use geckodriver's standard temporary add-on endpoint, without a Selenium dependency.
    driver = subprocess.Popen(["geckodriver", "--port", "0"], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True)
    try:
        line = next(line for line in driver.stdout if "Listening on" in line)
        url = "http://" + line.split()[-1] + "/session"
        capabilities = {"alwaysMatch": {"moz:firefoxOptions": {"args": ["-headless"]}}}
        response = requests.post(url, json={"capabilities": capabilities}, timeout=45)
        response.raise_for_status()
        session = url + "/" + response.json()["value"]["sessionId"]
        try:
            requests.post(session + "/moz/addon/install", json={"path": package, "temporary": True},
                          timeout=30).raise_for_status()
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                for handle in requests.get(session + "/window/handles", timeout=5).json()["value"]:
                    requests.post(session + "/window", json={"handle": handle}, timeout=5).raise_for_status()
                    current = requests.get(session + "/url", timeout=5).json()["value"]
                    if current.startswith("moz-extension://") and "/db.html#" in current:
                        assert unquote(current.split("#")[1]) == "passed"
                        return
                time.sleep(0.25)
            pytest.fail("No result from the installed Firefox background page")
        finally:
            requests.delete(session, timeout=15)
    finally:
        driver.terminate()
        driver.wait(timeout=10)
