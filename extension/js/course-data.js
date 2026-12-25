// Only the extension background context accesses the network and IndexedDB.
const DTUCourseData = (() => {
  const BASE = "https://raw.githubusercontent.com/SalisMaxima/dtu-course-analyzer/master/extension/db/";
  const packaged = file => chrome.runtime.getURL("db/" + file);
  let ready;
  let updating;

  async function download(file, limit) {
    const response = await fetch(BASE + file, {
      credentials: "omit", referrerPolicy: "no-referrer", redirect: "error",
      cache: "no-store", signal: AbortSignal.timeout(20000),
    });
    if (!response.ok || !response.body) throw new Error(`Dataset HTTP ${response.status}`);
    // Enforce the limit on decoded bytes even for compressed or chunked responses.
    const reader = response.body.getReader();
    const chunks = [];
    let length = 0;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      length += value.byteLength;
      if (length > limit) {
        await reader.cancel();
        throw new Error("Dataset response too large");
      }
      chunks.push(value);
    }
    return new Blob(chunks).arrayBuffer();
  }

  function openDatabase() {
    return new Promise((resolve, reject) => {
      const request = indexedDB.open("dtu-courses-v1", 1);
      request.onupgradeneeded = () => request.result.createObjectStore("courses");
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
  }

  function read(db, key) {
    return new Promise((resolve, reject) => {
      const request = db.transaction("courses").objectStore("courses").get(key);
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
  }

  function summaries(data) {
    const table = {};
    const fields = ["name", "name_en", "grading_scale", "avg", "avgp", "passpercent",
      "grade_participants", "review_participants", "qualityscore", "workload", "lazyscore"];
    for (const [id, row] of Object.entries(data)) {
      table[id] = {};
      for (const field of fields) {
        if (Object.hasOwn(row, field)) table[id][field] = row[field];
      }
    }
    return table;
  }

  // One commit: readers see either the old snapshot or all of the new one.
  function replace(db, data, version) {
    return new Promise((resolve, reject) => {
      const tx = db.transaction("courses", "readwrite");
      tx.oncomplete = resolve;
      tx.onabort = () => reject(tx.error || new Error("Dataset write aborted"));
      const store = tx.objectStore("courses");
      try {
        store.clear();
        for (const [id, row] of Object.entries(data)) store.put(row, id);
        store.put({ data: summaries(data), version }, "table");
        store.put(version, "version");
      } catch (error) {
        tx.abort();
        reject(error);
      }
    });
  }

  async function bundledData() {
    const response = await fetch(packaged("data.json"));
    if (!response.ok) throw new Error("Could not read packaged dataset");
    return response.arrayBuffer();
  }

  async function initialize() {
    const response = await fetch(packaged("version.json"));
    if (!response.ok) throw new Error("Could not read packaged version");
    const bundle = await response.json();
    if (bundle.preview === true) {
      return { data: JSON.parse(new TextDecoder().decode(await bundledData())) };
    }
    if (!DTUDataset.validVersion(bundle)) throw new Error("Invalid packaged version");
    let db;
    try {
      db = await openDatabase();
      const version = await read(db, "version");
      if (version) return { db, version, bundle };
    } catch (error) {
      console.error("DTU Analyzer: Local cache unavailable:", error);
      db = null;
    }
    const data = await DTUDataset.decode(await bundledData(), bundle);
    if (db) {
      try {
        await replace(db, data, bundle.sha256);
        return { db, version: bundle.sha256, bundle };
      } catch (error) {
        console.error("DTU Analyzer: Could not initialize local cache:", error);
      }
    }
    return { data, version: bundle.sha256, cacheUnavailable: true };
  }

  function local() {
    if (!ready) ready = initialize().catch(error => {
      ready = null;
      throw error;
    });
    return ready;
  }

  async function lookup(courseId) {
    const { db, data, version, cacheUnavailable } = await local();
    if (courseId === undefined) {
      return db ? read(db, "table") : { data: summaries(data), version, cacheUnavailable };
    }
    if (typeof courseId !== "string" || !DTUAnalyzer.isValidCourseId(courseId)) {
      throw new Error("Invalid course ID");
    }
    return { data: (db ? await read(db, courseId) : data[courseId]) ?? null };
  }

  async function check() {
    const current = await local();
    if (current.cacheUnavailable) {
      ready = null; // Retry opening storage at the next lookup or alarm.
      throw new Error("Updates require local storage");
    }
    if (!current.db) return; // Local preview.
    const version = JSON.parse(new TextDecoder().decode(await download("version.json", 1024)));
    if (!DTUDataset.validVersion(version)) throw new Error("Invalid upstream version");
    if (version.sha256 === current.version) return;
    const bytes = version.sha256 === current.bundle.sha256
      ? await bundledData() : await download("data.json", DTUDataset.MAX_BYTES);
    const data = await DTUDataset.decode(bytes, version);
    await replace(current.db, data, version.sha256);
    current.version = version.sha256;
  }

  function update() {
    if (!updating) updating = check().finally(() => { updating = null; });
    return updating;
  }

  return { lookup, update };
})();
