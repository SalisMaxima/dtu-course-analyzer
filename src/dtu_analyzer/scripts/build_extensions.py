"""Package the same reviewed sources for the Chrome and Firefox stores."""

import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


def build(extension=Path("extension"), output=Path("dist")):
    manifest = json.loads((extension / "manifest.json").read_text())
    version = json.loads((extension / "db/version.json").read_text())
    data = (extension / "db/data.json").read_bytes()
    if version != {"schema": 1, "sha256": hashlib.sha256(data).hexdigest(), "courses": len(json.loads(data))}:
        raise ValueError("Not a versioned release dataset; check the reviewed promotion")

    files = ["background.js", "contentscript.js", "db.html", "db/data.json", "db/version.json",
             *manifest["icons"].values(), "js/course-utils.js", "js/dataset.js", "js/course-data.js",
             "js/language-toggle.js", "js/table.js"]
    output.mkdir(parents=True, exist_ok=True)
    for browser in ("chrome", "firefox"):
        browser_manifest = dict(manifest)
        if browser == "firefox":
            browser_manifest["background"] = {
                "scripts": ["js/course-utils.js", "js/dataset.js", "js/course-data.js", "background.js"]
            }
            browser_manifest["browser_specific_settings"] = {"gecko": {
                "id": "dtu.course.analyzer@gmail.com",
                "strict_min_version": "140.0",
                "data_collection_permissions": {"required": ["none"]},
            }}
        archive = output / f"dtu-course-analyzer-{browser}-{browser_manifest['version']}.zip"
        with ZipFile(archive, "w", ZIP_DEFLATED) as stream:
            stream.writestr("manifest.json", json.dumps(browser_manifest, indent=2) + "\n")
            for name in files:
                stream.write(extension / name, name)
        print(f"Built {archive}")


if __name__ == "__main__":
    build()
