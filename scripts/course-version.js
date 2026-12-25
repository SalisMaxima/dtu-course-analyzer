// Run after promotion, before committing the reviewed bytes to the public feed.
const fs = require("node:fs");
const path = require("node:path");
const { createHash } = require("node:crypto");
require("../extension/js/course-utils.js");
const dataset = require("../extension/js/dataset.js");

async function main() {
  const dir = path.resolve(__dirname, "../extension/db");
  const bytes = fs.readFileSync(path.join(dir, "data.json"));
  const version = {
    schema: 1,
    sha256: createHash("sha256").update(bytes).digest("hex"),
    courses: Object.keys(JSON.parse(bytes)).length,
  };
  await dataset.decode(bytes, version);
  fs.writeFileSync(path.join(dir, "version.json"), JSON.stringify(version) + "\n");
}

main().catch(error => {
  console.error("Course publication refused:", error);
  process.exitCode = 1;
});
