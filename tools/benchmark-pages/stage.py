"""Add the Native capability and performance views to the generated documentation site."""
from pathlib import Path
import shutil
import sys

SOURCE = Path(__file__).resolve().parents[2] / "docs/capabilities"


def copy_files(source, destination, names):
    destination.mkdir(parents=True, exist_ok=True)
    for name in names:
        shutil.copyfile(source / name, destination / name)


def stage(site):
    capabilities = site / "capabilities"
    benchmarks = site / "benchmarks"
    application = benchmarks / "application"
    source = SOURCE / "benchmarks"

    copy_files(SOURCE, site, ["styles.css"])
    copy_files(SOURCE, capabilities, ["index.html", "app.js", "catalog.js", "ordinary-language.js", "og.png"])
    shutil.copytree(SOURCE / "dependencies", site / "dependencies", dirs_exist_ok=True)
    copy_files(source, benchmarks, [
        "index.html", "trends.html", "weekly.html", "comparison.html", "daily.css", "daily.js",
        "daily-model.mjs", "weekly.js", "benchmark.css", "app.js", "data.js",
    ])
    copy_files(source, application, [
        "representative.js", "representative-model.mjs", "representative-suite.json", "representative.css",
    ])
    shutil.copyfile(source / "representative.html", application / "index.html")

    # These links belong to the Native distribution of the pinned documentation generator.
    landing = site / "index.html"
    html = landing.read_text()
    docs = '<a href="/docs/">Docs</a>'
    if html.count(docs) != 1:
        raise ValueError("Expected one Docs link in the landing page navigation")
    links = [docs, '<a href="/capabilities/">Capabilities</a>', '<a href="/benchmarks/">Benchmarks</a>']
    landing.write_text(html.replace(docs, "\n\t\t\t\t".join(links)))


if __name__ == "__main__":
    stage(Path(sys.argv[1]))
