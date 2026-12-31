#!/usr/bin/env python3
"""Run the pinned metadata corpus against the ordinary compiler's metadata readers."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from compiler_sources import stage_sources


def literal(value):
    return json.dumps(value, ensure_ascii=False).replace("#{", "\\#{")


# Compile in the compiler module so byte handling uses the ordinary runtime.
IMPORTS = """import { unicode_identifier_point } from support/unicode_identifiers
import { compiler_literal_byte } from frontend/syntax/string_escapes
import { package_json_encode, package_json_quote, package_metadata_parse } from project/package_json
import { PackageManifest, package_manifest_model } from project/package_manifest
import { project_packages_lock } from project/packages
"""
PROBE = """
def metadata_render(lock: PackageLock): String
	mut packages := ProjectPackages.new(packages: [], loading: [], native_dependencies: [], aliases: lock.aliases, names: lock.names, checksum: lock.checksum, error: [""])
	lock.packages.each do |entry|
		manifest := PackageManifest.new(declaration_catalog: "", adapter_test_config: "", name: entry.name, version: entry.version, source_dir: "src", modes: [], packages: [], native_dependencies: [], checksum: entry.manifest_checksum, error: "")
		packages.packages.push(ResolvedLocalPackage.new(root: "", path: entry.path, source: entry.source, revision: entry.revision, checksum: entry.checksum, manifest: manifest, aliases: entry.aliases, names: entry.names))
	end
	return project_packages_lock(packages)
end

def compiler_main(_source: String, _mode: String, _file_mode: Boolean): Integer
"""


def probe(corpus):
    lines = [PROBE]
    expected = []

    def observe(expression, value, name):
        # Quote each observation so embedded newlines and control characters
        # cannot be confused with the probe's record delimiter.
        lines.append(f"\tputs(package_json_quote({expression}))")
        expected.append((name, value))

    for code in [*range(32), 127]:
        observe(f"integer_string(unicode_identifier_point(compiler_literal_byte({code})))",
                str(code), f"control character U+{code:04X}")
    for i, case in enumerate(corpus["configs"]):
        lines.append(f'\tc{i} := parse_project_config({literal(case["input"])})')
        observe(f"c{i}.error", "", case["name"])
        observe(f"package_config_model(c{i}.packages)", case["canonical"], case["name"])
        observe(f"package_checksum(package_config_model(c{i}.packages))", case["checksum"], case["name"])
    for i, case in enumerate(corpus["manifests"]):
        src = literal(case["input"])
        lines.append(f"\tm{i} := package_manifest_parse({src})")
        observe(f"m{i}.error", "", case["name"])
        observe(f"package_manifest_model(package_metadata_parse({src}, true), m{i}.name, m{i}.version, "
                f"m{i}.source_dir, m{i}.modes, m{i}.packages)", case["canonical"], case["name"])
        observe(f"m{i}.checksum", case["checksum"], case["name"])
    for i, case in enumerate(corpus["locks"]):
        lines.append(f'\tl{i} := package_lock_parse({literal(case["input"])})')
        observe(f"l{i}.error", "", case["name"])
        pretty = json.dumps(json.loads(case["canonical"]), indent=2, ensure_ascii=False) + "\n"
        observe(f"metadata_render(l{i})", pretty, case["name"])
    for case in corpus["invalid"]:
        reader = {"manifest": "package_manifest_parse", "config": "parse_project_config",
                  "lock": "package_lock_parse"}[case["kind"]]
        observe(f'{reader}({literal(case["input"])}).error', None, case["name"])
    blank_path = '{"name":"x","mode":"trb","packages":{"acme/x":{"path":"\\u3000"}}}'
    observe(f"parse_project_config({literal(blank_path)}).error", "TypeRB package acme/x requires a version or path",
            "escaped Unicode whitespace path")
    raw_path = blank_path.replace("\\u3000", "\u3000")
    observe(f"parse_project_config({literal(raw_path)}).error", "TypeRB package acme/x requires a version or path",
            "literal Unicode whitespace path")
    raw = '{"\\ue000":1,"\\ud83d\\ude00":2,"text":"<>&\\u2028\\u2029\\b\\f"}'
    observe(f"package_json_encode(package_metadata_parse({literal(raw)}, false), 0, true)",
            '{"text":"<>&\u2028\u2029\\b\\f","😀":2,"\ue000":1}', "UTF-16 key order")
    observe("package_metadata_parse(compiler_literal_byte(255), false).error[0]", None, "invalid UTF-8")
    observe('package_metadata_parse(compiler_literal_byte(239) + compiler_literal_byte(187) + '
            'compiler_literal_byte(191) + "{}", true).error[0]', None, "BOM")
    return "\n".join(lines + ["\treturn 0", "end", ""]), expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("core", type=Path)
    parser.add_argument("--qbe", type=Path, required=True)
    parser.add_argument("--profile")
    args = parser.parse_args()
    target = ["--target", args.profile] if args.profile else []
    repo = Path(__file__).resolve().parents[1]
    corpus = json.loads((repo / "fixtures/projects/package-metadata.json").read_bytes())
    body, expected = probe(corpus)
    with tempfile.TemporaryDirectory(prefix="metadata-contract-") as temporary:
        root = Path(temporary)
        stage_sources([repo / "compiler/src"], root / "source")
        source = root / "source/compiler.trb"
        original = source.read_text()
        source.write_text(IMPORTS + original.replace("def compiler_main(", "def metadata_original_main(", 1) + body)
        output = root / "probe"
        subprocess.run([args.core.resolve(), "build", source, "--output", output, "--qbe", args.qbe.resolve(),
                        "--cc", "/usr/bin/cc", *target], check=True, timeout=300)
        result = subprocess.check_output([output, "--source-content", "metadata-contract", "probe"], timeout=60)
    observed = result.removesuffix(b"\n").split(b"\n")
    assert len(observed) == len(expected), (len(observed), len(expected))
    for (name, want), line in zip(expected, observed):
        actual = json.loads(line)
        assert (actual != "" if want is None else actual == want), (name, actual, want)
    print(f"package metadata: {sum(len(corpus[k]) for k in ('configs', 'manifests', 'locks', 'invalid'))} "
          "shared cases and Unicode probes passed")


if __name__ == "__main__":
    main()
