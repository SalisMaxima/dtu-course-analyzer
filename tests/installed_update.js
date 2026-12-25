// Appended only to the background script in temporary integration-test packages.
// Count real fetches, including those triggered by browser events, without stubbing responses.
(() => {
  const requests = [];
  const fetchResource = globalThis.fetch.bind(globalThis);
  globalThis.fetch = (url, options) => {
    if (url.startsWith("https://raw.githubusercontent.com/")) requests.push(url.split("/").pop());
    return fetchResource(url, options);
  };

  const report = result => api.tabs.create({ url: chrome.runtime.getURL("db.html#" + encodeURIComponent(result)) });
  const update = DTUCourseData.update;
  DTUCourseData.update = async () => {
    try {
      await update();
      const alarm = await api.alarms.get(UPDATE_ALARM);
      if (alarm?.periodInMinutes !== 1440) throw Error("Daily alarm missing");
      const { version } = await DTUCourseData.lookup();
      if (version !== "EXPECTED_DATASET_SHA256") throw Error("Downloaded snapshot not activated");
      if (requests.join() === "version.json,data.json") {
        // Advance the deadline and let a real alarm trigger the unchanged check.
        await api.storage.local.set({ nextCourseCheck: 0 });
        await api.alarms.create(UPDATE_ALARM, { when: Date.now() + 2000 });
      } else if (requests.join() === "version.json,data.json,version.json") {
        await report("passed");
      } else {
        throw Error(`Unexpected requests: ${requests.join()}`);
      }
    } catch (error) {
      await report(`${error.message} (${requests.join()})`);
    }
  };
})();
