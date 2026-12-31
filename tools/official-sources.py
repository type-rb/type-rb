#!/usr/bin/env python3
"""Sync or verify the bundled official sources against pinned reference Git objects."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
SOURCE_ROOT = "internal/official/packages"
BUNDLE = Path("vendor/type-rb/official")
INDEXER_SOURCE = "internal/nativepackage/indexer.mjs"
INDEXER_MODULE = Path("compiler/cli/npm_indexer_source.trb")
CATALOG = Path("compiler/src/project/official_catalog.trb")
URL_SOURCE = "internal/stdlib/url.go"
URL_ADAPTER = Path("compiler/packages/internal/url.trb")
JSON_ADAPTER = Path("compiler/packages/internal/json.trb")
STDLIB_SOURCES = {"url": URL_SOURCE, "json": "internal/stdlib/json.go", "jsonc": "internal/stdlib/jsonc.go", "time": "internal/stdlib/time.go", "hex": "internal/stdlib/hex.go", "base64": "internal/stdlib/base64.go", "path": "internal/stdlib/path.go", "hash": "internal/stdlib/hash.go", "hmac": "internal/stdlib/hmac.go", "file": "internal/stdlib/file.go", "dir": "internal/stdlib/dir.go", "errors": "internal/stdlib/errors.go"}
NATIVE_ADAPTERS = ["time", "time_calendar", "time_parse", "time_zones", "time_host", "web_context", "hex", "base64", "encoding_bytes", "secure_random", "entropy", "web_dispatch", "web_timeout", "network_host", "web_server", "oidc", "oidc_json", "oidc_host", "oidc_http"]
STDLIB_SOURCES["unicode"] = "internal/stdlib/unicode.go"
STDLIB_SOURCES["test"] = "internal/stdlib/registry.go"
STDLIB_SOURCES["process"] = "internal/stdlib/process.go"
NATIVE_ADAPTERS.append("process")
NATIVE_ADAPTERS.append("sqlite")
NATIVE_ADAPTERS.extend(["jobs_sql", "jobs_sqlite", "jobs_mysql"])
NATIVE_ADAPTERS.append("jobs_worker")
NATIVE_ADAPTERS.extend(["orm_sql", "mysql_rows", "orm_mysql", "orm_sqlite"])
NATIVE_ADAPTERS.append("unicode_ranges")
NATIVE_ADAPTERS.extend(["web_logger", "browser"])
NATIVE_ADAPTERS.append("random")
NATIVE_ADAPTERS.extend(["cli", "diagnostic_quoting"])
# Embedded sources live in one generated module per family. The compiler checks
# its own closure through the reference compiler, whose String indexing copies
# the whole module source, so one large module dominates that check.
CATALOG_MODULES = Path("compiler/src/project/official")
NATIVE_FAMILIES = {
    "cli": ["cli"],
    "json": ["json", "diagnostic_quoting"],
    "text": ["url", "unicode_ranges", "hex", "base64", "encoding_bytes", "secure_random", "random", "entropy", "process"],
    "time": ["time", "time_calendar", "time_parse", "time_zones", "time_host"],
    "web": ["browser", "web_context", "web_dispatch", "web_timeout", "web_server", "web_logger", "network_host"],
    "oidc": ["oidc", "oidc_json", "oidc_host", "oidc_http"],
    "orm": ["sqlite", "orm_sql", "mysql_rows", "orm_mysql", "orm_sqlite"],
    "jobs": ["jobs_sql", "jobs_sqlite", "jobs_mysql", "jobs_worker"],
}
REPOSITORY = "https://github.com/type-rb/type-rb-go"


class ValidationError(Exception):
    pass


def git(checkout, *args, data=None):
    result = subprocess.run(["git", "--no-replace-objects", "-C", str(checkout), *args],
                            input=data, capture_output=True)
    if result.returncode:
        raise ValidationError("cannot read pinned reference Git objects: " +
                              result.stderr.decode("utf-8", "replace").strip())
    return result.stdout


def read_blobs(checkout, objects):
    # --batch can report individual missing objects even when Git exits zero.
    # Frame by byte count, not lines: package files can contain arbitrary bytes.
    data = git(checkout, "cat-file", "--batch", data=b"".join(oid + b"\n" for oid in objects.values()))
    files = {}
    offset = 0
    for path, oid in objects.items():
        header = data.find(b"\n", offset)
        fields = data[offset:header].split()
        if header < 0 or len(fields) != 3 or fields[:2] != [oid, b"blob"] or not fields[2].isdigit():
            raise ValidationError("invalid pinned blob for " + path)
        start = header + 1
        end = start + int(fields[2])
        if data[end:end + 1] != b"\n":
            raise ValidationError("truncated pinned blob for " + path)
        files[path] = data[start:end]
        offset = end + 1
    if offset != len(data):
        raise ValidationError("unexpected pinned blob data")
    return files


def reference_files(root, checkout):
    revision = (root / "TYPE_RB_REVISION").read_text().strip()
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValidationError("TYPE_RB_REVISION must be an exact commit id")
    if git(checkout, "cat-file", "-t", revision).strip() != b"commit":
        raise ValidationError("TYPE_RB_REVISION must identify a commit")
    objects = {}
    required = {source: ("stdlib/" + name + ".go", name.upper() + " source")
                for name, source in STDLIB_SOURCES.items()}
    required[INDEXER_SOURCE] = (INDEXER_SOURCE, "TypeScript declaration indexer")
    required["LICENSE"] = ("LICENSE", "reference license")
    entries = git(checkout, "ls-tree", "-rz", "--full-tree", revision, "--", SOURCE_ROOT, *required)
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        metadata, raw_path = entry.split(b"\t", 1)
        mode, kind, oid = metadata.split()
        source_path = raw_path.decode("utf-8")
        if source_path in required:
            name, label = required[source_path]
            if mode != b"100644" or kind != b"blob":
                raise ValidationError("pinned " + label + " must be a regular file")
        else:
            # Recursive ls-tree lists children instead of a required file's directory entry.
            if not source_path.startswith(SOURCE_ROOT + "/"):
                for source, (_, label) in required.items():
                    if source_path.startswith(source + "/"):
                        raise ValidationError("pinned " + label + " must be a regular file")
            relative = source_path.removeprefix(SOURCE_ROOT + "/")
            path = PurePosixPath(relative)
            if (source_path == relative or path.is_absolute() or ".." in path.parts or
                    path.as_posix() != relative or "\\" in relative):
                raise ValidationError("invalid reference package path: " + source_path)
            if mode != b"100644" or kind != b"blob":
                raise ValidationError("reference package must be a regular file: " + source_path)
            name = "packages/" + relative
        if name in objects:
            raise ValidationError("duplicate pinned file: " + source_path)
        objects[name] = oid
    if not any(name.endswith("/trbpackage.jsonc") for name in objects):
        raise ValidationError("pinned reference has no official package manifests")
    for name, label in required.values():
        if name not in objects:
            raise ValidationError("pinned " + label + " must be a regular file")
    files = read_blobs(checkout, objects)
    for name in STDLIB_SOURCES:
        pinned_standard_source(files["stdlib/" + name + ".go"], name)
    provenance = {
        "schemaVersion": 1,
        "repository": REPOSITORY,
        "revision": revision,
        "sourceRoot": SOURCE_ROOT,
        "files": [
            {"path": name,
             "source": (name if name in ("LICENSE", INDEXER_SOURCE)
                        else STDLIB_SOURCES[PurePosixPath(name).stem] if name.startswith("stdlib/")
                        else SOURCE_ROOT + "/" + name[len("packages/"):]),
             "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            for name, data in sorted(files.items())
        ],
    }
    files["provenance.json"] = (json.dumps(provenance, indent=2) + "\n").encode("utf-8")
    return files


def bundle_files(root):
    bundle = root / BUNDLE
    for path in (root / "vendor", root / "vendor/type-rb", bundle):
        if path.is_symlink():
            raise ValidationError("bundle contains a symlink: " + str(path))
    if not bundle.is_dir():
        raise ValidationError("official source bundle is missing")
    files = {}
    for directory, directories, names in os.walk(bundle, followlinks=False):
        for name in directories + names:
            path = Path(directory) / name
            if path.is_symlink():
                raise ValidationError("bundle contains a symlink: " + str(path.relative_to(bundle)))
        for name in names:
            path = Path(directory) / name
            if not path.is_file():
                raise ValidationError("bundle entry must be a regular file: " + str(path))
            files[path.relative_to(bundle).as_posix()] = path.read_bytes()
    return files


def typerb_string(value):
    # Escape interpolation after escaping backslashes, preserving the raw value.
    return json.dumps(value, ensure_ascii=False).replace("#{", "\\#{")


def pinned_standard_source(data, name):
    if name == "unicode":
        # The reference writes the version and five tables before its TypeRB
        # implementation. The generated header supplies those same Go tables.
        start = b'stdunicode.Version + `"\n'
        end = b'\n`)\n\treturn source.String()\n}'
        if data.count(start) != 1 or data.count(end) != 1:
            raise ValidationError("unrecognized pinned UNICODE source boundary")
        body = data.split(start, 1)[1].split(end, 1)[0]
        # Packed range storage supplies _in_ranges. Keep the pinned scalar
        # predicates, public class and conversion implementation byte-for-byte.
        boundary = b"def _valid_scalar(value: Integer): Boolean\n"
        before, marker, operations = body.partition(boundary)
        if not marker or before.count(b"def _in_ranges(") != 1 or boundary in operations:
            raise ValidationError("unrecognized pinned Unicode range helper")
        return (marker + operations).decode("utf-8") + "\n"
    if name == "test":
        # The wrapper is a single raw literal inside the registry, rather than
        # a source-returning function. Anchor both package entries so an added
        # or moved literal cannot silently select a different provider.
        start = b'\t"trb/std/test": {\n'
        finish = b'\t"trb/internal/test": {\n'
        if (len(re.findall(rb"^package stdlib\n", data, re.M)) != 1 or
                data.count(start) != 1 or data.count(finish) != 1):
            raise ValidationError("unrecognized pinned TEST source boundary")
        entry = data.split(start, 1)[1].split(finish, 1)
        if len(entry) != 2:
            raise ValidationError("unrecognized pinned TEST source boundary")
        matches = re.findall(rb"\t\tSource: `([^`]*)`,\n\t\tKind: Portable,", entry[0])
        if len(matches) != 1:
            raise ValidationError("unrecognized pinned TEST source boundary")
        return matches[0].decode("utf-8")
    boundary = rb"package stdlib\n\nfunc " + re.escape(name.encode()) + rb"Source\(\) string \{\n\treturn `([^`]*)`\n\}\n"
    if name in {"time", "path", "dir", "errors"}:
        # The pinned file also owns the reference intrinsic registry. Extract
        # only its final raw TypeRB wrapper, preserving every source byte.
        marker = b"func " + name.encode() + b"Source() string {\n\treturn `"
        if data.count(marker) != 1 or not data.startswith(b"package stdlib\n"):
            raise ValidationError("unrecognized pinned " + name.upper() + " source boundary")
        boundary = rb"[\s\S]*" + re.escape(marker) + rb"([^`]*)`\n\}\n"
    match = re.fullmatch(boundary, data)
    if match is None:
        raise ValidationError("unrecognized pinned " + name.upper() + " source boundary")
    return match[1].decode("utf-8")


def pinned_url_source(data):
    return pinned_standard_source(data, "url")


def adapter_source(root, relative=URL_ADAPTER):
    path = root / relative
    for parent in (path, *path.parents):
        if parent == root:
            break
        if parent.is_symlink():
            raise ValidationError("standard adapter contains a symlink")
    return path.read_text()


def catalog_manifest(path, data):
    def fields(pairs):
        result = {}
        for name, value in pairs:
            if name in result:
                raise ValidationError(f"{path}: duplicate field {name}")
            result[name] = value
        return result

    def invalid_number(value):
        raise ValidationError(f"{path}: invalid JSON number {value}")

    # Protect quoted strings and keep token boundaries across comments.
    token = r'"(?:[^"\\]|\\.)*"|//[^\r\n]*|/\*.*?\*/'
    source = re.sub(token, lambda m: m[0] if m[0].startswith('"') else " ",
                    data.decode("utf-8"), flags=re.DOTALL)
    try:
        result = json.loads(source, object_pairs_hook=fields, parse_constant=invalid_number)
    except json.JSONDecodeError as error:
        raise ValidationError(f"{path}: {error}") from error
    if not isinstance(result, dict):
        raise ValidationError(f"{path}: expected a manifest object")
    return result


def catalog_source(files):
    packages = []
    names = set()
    for path, data in sorted(files.items()):
        if not path.endswith("/trbpackage.jsonc"):
            continue
        manifest = catalog_manifest(path, data)
        name, module, source = (manifest[key] for key in ("name", "module", "source"))
        if not all(isinstance(value, str) and value for value in (name, module, source)):
            raise ValidationError("official catalog requires name, module and source: " + path)
        source_path = PurePosixPath(path).parent / source
        if source_path.is_absolute() or ".." in source_path.parts or source_path.as_posix() not in files:
            raise ValidationError("invalid official catalog source: " + path)
        aliases = manifest.get("aliases", [])
        if not isinstance(aliases, list) or not all(isinstance(alias, str) and alias for alias in aliases):
            raise ValidationError("invalid official catalog aliases: " + path)
        for key in [name, *aliases]:
            if key in names:
                raise ValidationError("duplicate official catalog name: " + key)
            names.add(key)
        # Web's portable value source is checked in full. Generated semantic
        # APIs remain unavailable until their providers are implemented; this
        # admits source loading, not routes, server or codec-provider support.
        portable_value_source = (name == "trb/web" and
                                 manifest.get("semanticProvider") == "trb.web" and
                                 manifest.get("typeProvider") == "trb.web" and
                                 manifest.get("projectProvider") == "trb.web.routes")
        testing_source = (name == "trb/web/testing" and
                          manifest.get("semanticProvider") == "trb.web.testing" and
                          not manifest.get("typeProvider") and not manifest.get("projectProvider"))
        jobs_source = (name == "trb/jobs" and manifest.get("typeProvider") == "trb.jobs" and
                       manifest.get("projectProvider") == "trb.jobs.manifest" and not manifest.get("semanticProvider"))
        sqlite_orm_source = (name == "trb/orm" and manifest.get("typeProvider") == "trb.orm" and
                             manifest.get("projectProvider") == "trb.orm.schema" and not manifest.get("semanticProvider"))
        sqlite_jobs_source = (name == "trb/jobs/sql" and manifest.get("projectProvider") == "trb.jobs.sql" and
                              not manifest.get("typeProvider") and not manifest.get("semanticProvider"))
        react = (name == "trb/platform/typescript/react" and manifest.get("kind") == "platform" and
                 manifest.get("targets") == ["typescript"] and manifest.get("semanticProvider") == "trb.typescript.react" and
                 manifest.get("typeProvider") == "trb.typescript.react" and not manifest.get("projectProvider") and
                 manifest.get("nativeDependencies") == {"typescript": dict.fromkeys(
                     ("@types/react", "@types/react-dom", "react", "react-dom"), "latest")})
        browser = (name == "trb/platform/typescript/browser" and manifest.get("kind") == "platform" and
                   manifest.get("targets") == ["typescript"] and manifest.get("semanticProvider") == "trb.typescript.browser" and
                   not any(manifest.get(key) for key in ("typeProvider", "projectProvider", "nativeDependencies")))
        cli = (name == "trb/cli" and module == "trb/cli/index" and manifest.get("kind") == "portable" and
               manifest.get("targets") == ["go"] and manifest.get("semanticProvider") == "trb.cli" and
               manifest.get("projectProvider") == "trb.cli.schema" and
               not any(manifest.get(key) for key in ("typeProvider", "nativeDependencies")))
        supported = browser or react or cli or (name != "trb/cli" and manifest.get("kind", "portable") == "portable" and
                     not manifest.get("targets") and
                     (portable_value_source or testing_source or jobs_source or sqlite_jobs_source or sqlite_orm_source or
                      not any(manifest.get(key) for key in ("semanticProvider", "typeProvider", "projectProvider"))))
        packages.append((name, aliases, module, files[source_path.as_posix()].decode("utf-8"), supported))
    lines = ["# Generated by tools/official-sources.py from the pinned reference bundle.",
             "# Source String values preserve the upstream bytes; do not edit this catalog.", "",
             "def official_source_kind(path: String): Integer"]
    for index, (name, aliases, *_rest) in enumerate(packages, 100):
        condition = " || ".join("path == " + typerb_string(key) for key in [name, *aliases])
        lines += ["\tif " + condition, "\t\treturn " + str(index), "\tend"]
    lines += ["\treturn 0", "end", ""]
    for function, type_name, column, default in (("official_source_name", "String", 2, '""'),
                                               ("official_source_text", "String", 3, '""'),
                                               ("official_source_supported", "Boolean", 4, "false")):
        lines += [f"def {function}(kind: Integer): {type_name}"]
        for index, package in enumerate(packages, 100):
            value = package[column]
            literal = ("true" if value else "false") if isinstance(value, bool) else typerb_string(value)
            lines += ["\tif kind == " + str(index), "\t\treturn " + literal, "\tend"]
        lines += ["\treturn " + default, "end", ""]
    return "\n".join(lines).encode("utf-8")


def source_module(sources):
    lines = ["# Generated by tools/official-sources.py from the pinned reference bundle.",
             "# Source String values preserve the upstream bytes; do not edit this module.", ""]
    for name, source in sources:
        lines += [f"def {name}(): String", "\treturn " + typerb_string(source), "end", ""]
    return "\n".join(lines).encode("utf-8")


def browser_source(upstream, supplement):
    """Add methods only at the pinned top-level class boundaries."""
    text = upstream.decode("utf-8")
    marker = "import { Body, Header, Headers } from trb/http"
    if text.count(marker) != 1:
        raise ValidationError("unrecognized browser imports")
    text = text.replace(marker, "import { Body, Header, Headers, HttpMethod } from trb/http")
    prefix, marker, rest = supplement.partition("class Response<T>\n")
    supplement = marker + rest
    for name in ("Response<T>", "HttpClient"):
        start = "class " + name + "\n"
        if text.count(start) != 1 or supplement.count(start) != 1:
            raise ValidationError("unrecognized browser class " + name)
        _, rest = supplement.split(start)
        methods, end, after = rest.partition("\nend\n")
        owner = text.index(start)
        boundary = text.find("\nend\n", owner)
        if not end or boundary == -1:
            raise ValidationError("unterminated browser class " + name)
        text = text[:boundary] + "\n" + methods + text[boundary:]
        supplement = after
    return prefix + text + supplement


def catalog_files(files, adapters):
    """Every generated catalog module by repository path."""
    owned = [name for names in NATIVE_FAMILIES.values() for name in names]
    if len(owned) != len(set(owned)) or set(owned) != set(adapters):
        raise ValidationError("every Native adapter needs exactly one catalog family")
    result = {INDEXER_MODULE: source_module([("npm_indexer_source", files[INDEXER_SOURCE].decode("utf-8"))]),
              CATALOG: catalog_source(files),
              CATALOG_MODULES / "standard.trb": source_module(
                  ("pinned_" + name + "_source", pinned_standard_source(files["stdlib/" + name + ".go"], name))
                  for name in STDLIB_SOURCES)}
    browser = "packages/trb/platform/typescript/browser/src/index.trb"
    if browser in files:
        adapters = dict(adapters, browser=browser_source(files[browser], adapters["browser"]))
    for family, names in NATIVE_FAMILIES.items():
        result[CATALOG_MODULES / (family + ".trb")] = source_module(
            ("native_" + name + "_source", adapters[name]) for name in names)
    return result


def native_adapters(root):
    paths = {"url": URL_ADAPTER, "json": JSON_ADAPTER}
    paths.update({name: Path("compiler/packages/internal") / (name + ".trb") for name in NATIVE_ADAPTERS})
    return {name: adapter_source(root, path) for name, path in paths.items()}


def catalog_path(root, relative=CATALOG):
    destination = root / relative
    for path in [destination, *destination.parents]:
        if path == root:
            break
        if path.is_symlink():
            raise ValidationError("official catalog contains a symlink: " + str(path))
    return destination


def check(root, checkout):
    expected = reference_files(root, checkout)
    actual = bundle_files(root)
    missing = sorted(expected.keys() - actual.keys())
    extra = sorted(actual.keys() - expected.keys())
    if missing:
        raise ValidationError("official source bundle is missing: " + missing[0])
    if extra:
        raise ValidationError("official source bundle has an unexpected file: " + extra[0])
    for name in sorted(expected):
        if actual[name] != expected[name]:
            raise ValidationError("official source bundle differs from TYPE_RB_REVISION: " + name)
    modules = catalog_files(expected, native_adapters(root))
    for relative, data in modules.items():
        catalog = catalog_path(root, relative)
        if not catalog.is_file() or catalog.read_bytes() != data:
            raise ValidationError("official source catalog differs from TYPE_RB_REVISION: " + relative.as_posix())
    for path in sorted((root / CATALOG_MODULES).iterdir()):
        if path.relative_to(root) not in modules:
            raise ValidationError("official source catalog has an unexpected file: " + path.relative_to(root).as_posix())
    return len(expected) - 1


def sync(root, checkout):
    expected = reference_files(root, checkout)
    catalogs = [(catalog_path(root, relative), data)
                for relative, data in catalog_files(expected, native_adapters(root)).items()]
    bundle = root / BUNDLE
    for path in (root / "vendor", root / "vendor/type-rb", bundle):
        if path.is_symlink():
            raise ValidationError("bundle contains a symlink: " + str(path))
    if bundle.exists():
        bundle_files(root)
    bundle.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="official-sources-", dir=bundle.parent) as tmp:
        staging = Path(tmp) / "bundle"
        for name, data in expected.items():
            destination = staging / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
        backup = Path(tmp) / "previous"
        if bundle.exists():
            bundle.rename(backup)
        try:
            staging.rename(bundle)
        except OSError:
            if backup.exists():
                backup.rename(bundle)
            raise
    for catalog, data in catalogs:
        catalog.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(prefix="official-catalog-", dir=catalog.parent, delete=False) as staged:
            staged.write(data)
            staged_path = Path(staged.name)
        try:
            staged_path.replace(catalog)
        finally:
            staged_path.unlink(missing_ok=True)
    return len(expected) - 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference-checkout", required=True, type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true")
    action.add_argument("--write", action="store_true")
    args = parser.parse_args()
    try:
        count = (sync if args.write else check)(ROOT, args.reference_checkout)
    except (ValidationError, OSError, UnicodeError, ValueError) as error:
        print("official sources: " + str(error), file=sys.stderr)
        return 1
    print(f"official sources: {'synced' if args.write else 'verified'} {count} pinned files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
