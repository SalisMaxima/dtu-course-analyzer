// Firefox loads these as ordered background scripts instead of a service worker.
if (typeof importScripts === "function") {
    importScripts("js/course-utils.js", "js/dataset.js", "js/course-data.js");
}

// All tabs submit operations to one queue; no tab overwrites a stale snapshot.
let comparisonQueue = Promise.resolve();
chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    if (!message || message.type !== "updateComparison") return;
    const operation = comparisonQueue.then(async () => {
        if (!["toggle", "clear"].includes(message.action)) throw new Error("Invalid comparison action");
        const current = await DTUAnalyzer.readSelection();
        const result = message.action === "clear"
            ? { selection: [] }
            : DTUAnalyzer.toggleSelection(current, message.courseId);
        if (!result.invalid && !result.limitReached) {
            result.selection = await DTUAnalyzer.writeSelection(result.selection);
        }
        return result;
    });
    comparisonQueue = operation.catch(() => {});
    operation.then(sendResponse, (error) => sendResponse({ error: error.message }));
    return true;
});

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    if (!message || !["getCourse", "getCourseTable"].includes(message.type)) return;
    const courseId = message.type === "getCourseTable" ? undefined : message.courseId ?? null;
    DTUCourseData.lookup(courseId).then(sendResponse, error => sendResponse({ error: error.message }));
    return true;
});

const UPDATE_ALARM = "dtu-course-data";
const DAY_MINUTES = 24 * 60;
const api = globalThis.browser || chrome;

let scheduling;

function scheduleUpdates() {
    if (!scheduling) {
        scheduling = (async () => {
            // Firefox clears alarms on restart. Preserve the deadline across short sessions.
            const { nextCourseCheck = 0 } = await api.storage.local.get("nextCourseCheck");
            const now = Date.now();
            const due = nextCourseCheck <= now || nextCourseCheck > now + DAY_MINUTES * 60000;
            const when = due ? now + DAY_MINUTES * 60000 : nextCourseCheck;
            await api.alarms.create(UPDATE_ALARM, { when, periodInMinutes: DAY_MINUTES });
            if (due) {
                await api.storage.local.set({ nextCourseCheck: when });
                await DTUCourseData.update();
            }
        })().finally(() => { scheduling = null; });
    }
    return scheduling;
}

function runUpdates() {
    scheduleUpdates().catch(error => console.warn("DTU Analyzer: Course update failed:", error));
}

chrome.runtime.onInstalled.addListener(runUpdates);
chrome.runtime.onStartup.addListener(runUpdates);
chrome.alarms.onAlarm.addListener(alarm => {
    if (alarm.name === UPDATE_ALARM) runUpdates();
});

// Update listener for the browser action button (top right icon)
chrome.action.onClicked.addListener((tab) => {
    chrome.tabs.create({ url: chrome.runtime.getURL('db.html') });
});

chrome.runtime.onMessage.addListener((message) => {
    if (!message || message.type !== "openComparison") return;

    const comparisonPage = chrome.runtime.getURL("db.html");
    const comparisonUrl = comparisonPage + "#compare";

    const openNewTab = () => {
        chrome.tabs.create({ url: comparisonUrl }, () => {
            if (chrome.runtime.lastError) {
                console.error("DTU Analyzer: Could not open the comparison tab:", chrome.runtime.lastError.message);
            }
        });
    };

    const reuseTab = (context) => {
        chrome.tabs.update(context.tabId, { active: true, url: comparisonUrl }, () => {
            if (chrome.runtime.lastError) {
                // The tab can be closed between the lookup and the update
                console.warn("DTU Analyzer: Could not reuse the comparison tab:", chrome.runtime.lastError.message);
                openNewTab();
                return;
            }
            chrome.windows.update(context.windowId, { focused: true }, () => {
                if (chrome.runtime.lastError) {
                    console.warn("DTU Analyzer: Could not focus the comparison window:", chrome.runtime.lastError.message);
                }
            });
        });
    };

    // getContexts lists our own extension pages without the "tabs" permission,
    // which tabs.query would otherwise need to filter by url
    if (typeof chrome.runtime.getContexts !== "function") {
        openNewTab();
        return;
    }

    chrome.runtime.getContexts({ contextTypes: ["TAB"] }, (contexts) => {
        if (chrome.runtime.lastError) {
            console.warn("DTU Analyzer: Could not list open extension pages:", chrome.runtime.lastError.message);
            openNewTab();
            return;
        }

        const existing = (contexts || []).find((context) =>
            context.tabId > 0 && context.documentUrl && context.documentUrl.startsWith(comparisonPage)
        );
        if (!existing) {
            openNewTab();
            return;
        }
        reuseTab(existing);
    });
});
