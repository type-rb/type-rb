"""Check navigation, assets and data in the finished canonical Native reports."""
from html.parser import HTMLParser
from pathlib import Path
import sys
from urllib.parse import urljoin, urlsplit


class Resources(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        key = "href" if tag in ("a", "link") else "src" if tag in ("script", "img") else None
        if key and attrs.get(key):
            self.urls.append(attrs[key])


def check(site):
    pages = ["/capabilities/", "/dependencies/", "/benchmarks/", "/benchmarks/application/",
             "/benchmarks/trends.html", "/benchmarks/weekly.html", "/benchmarks/comparison.html"]
    files = ["benchmarks/daily-state.json", "benchmarks/weekly-state.json",
             "benchmarks/application/representative-state.json", "benchmarks/application/representative-suite.json",
             "benchmarks/daily-model.mjs", "benchmarks/application/representative-model.mjs"]
    for name in files:
        if not (site / name).is_file():
            raise ValueError(f"Missing published resource {name}")
    for route in ["/", *pages]:
        page = site / route.lstrip("/")
        reader = Resources()
        reader.feed((page / "index.html" if route.endswith("/") else page).read_text())
        if route == "/" and not {"/benchmarks/", "/capabilities/"}.issubset(reader.urls):
            raise ValueError("The landing page must link to both Native reports")
        for url in reader.urls:
            target = urlsplit(urljoin("https://type-rb.github.io" + route, url))
            if target.netloc != "type-rb.github.io":
                continue
            path = site / target.path.lstrip("/")
            if target.path.startswith("/type-rb-native/") or not (path / "index.html" if target.path.endswith("/") else path).is_file():
                raise ValueError(f"{route} links to missing or obsolete page {url}")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
