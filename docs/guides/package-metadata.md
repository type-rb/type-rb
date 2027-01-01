# Package metadata contract

Both compilers use the same input rules for `trbconfig.jsonc`, `trbpackage.jsonc`
and `trb.lock`. Checksums identify normalized package requirements and
declarations. See [TypeRB packages](packages.md) for dependency syntax and
package resolution.

## Input profile

All three files must contain valid UTF-8 without a byte order mark. Object field
names match the schema exactly, including case. Duplicate keys are rejected in
every object after decoding escapes: `"name"` and `"na\u006de"` are the same key.
Unknown fields are rejected in schema-owned objects, including nested configuration
and dependency requirements. Dictionary keys, such as package aliases, follow
their own package rules. Package-owned `packageOptions` payloads have their own
schemas; their Unicode and duplicate keys still obey this profile.

Strings must contain valid Unicode scalar values. Isolated surrogate escapes are
rejected; valid surrogate pairs are decoded. Unicode normalization is not applied.
One complete JSON value is required, with no trailing content. Nesting is limited
to 128 levels.

Both `trbconfig.jsonc` and `trbpackage.jsonc` allow `//` line comments and
non-nested `/* ... */` block comments between tokens. Comments do not affect
the project or local manifest checksum. A Git package checksum covers the
directory contents, including comments in its manifest. `trb.lock` requires
strict JSON without comments. None of these files allows trailing commas.

Optional schema-owned fields may be omitted, but `null` is rejected unless the
field explicitly permits it. `db.database` and package-owned option payloads may
be null.

Manifest `formatVersion` must be the integer token `1`; `1.0`, `1e0`, strings and
booleans are rejected. `name` and semantic `version` are required. A present
`sourceDir` must be a nonempty string, and present `modes` must be a nonempty array
of distinct declared mode names. These rules do not make either field required.
Dependency object `source`, `version` and `path` must be nonempty strings when
present. Local path requirements cannot contain source or version; other
requirements must specify a version. Whitespace, path spelling and version
spelling are preserved rather than silently rewritten for hashing.

## Semantic normalization

Both `"v1.2.3"` and `{"version":"v1.2.3"}` normalize to
`{"version":"v1.2.3"}`. An explicit source remains explicit; the checksum does
not resolve it to a clone URL or revision. A local requirement normalizes to
`{"path":"../contracts"}`. Paths are not made absolute or resolved through the
filesystem in the checksum model.

The project checksum covers only the normalized `packages` map. Omitting it and
writing `{}` produce the same model. Project name, selected mode, output directory,
host dependencies and package options do not enter this checksum.

The manifest model has the following fields:

| Field | Normalized meaning |
| --- | --- |
| `formatVersion`, `name`, `version` | Required validated values |
| `sourceDir` | Authored value, or `"src"` when omitted |
| `modes` | Omitted when omitted in the input; otherwise sorted as a set |
| `packages` | Normalized requirements; `{}` when absent |
| `nativeDependencies` | Mode-to-dependency maps; empty mode maps removed; `{}` when absent |
| `declarationProviders`, `declarationAdapters`, `runtimeAdapters` | Authored mode-to-path maps; `{}` when absent |
| `adapterTests` | Mode-to-`{config,command}` objects; `{}` when absent |

An omitted `modes` remains different from an explicit list. Runtime expansion of
the default list does not change the checksum when a compiler adds a mode.
Reordering an explicit list leaves its checksum unchanged. Command argument
order, including empty argument strings, is preserved. Existing validation of
adapter paths, commands and dependencies remains applicable.

## Checksum bytes

The normalized models are wrapped in distinct domains:

```json
{"kind":"project-packages","packages":{"acme/widgets":{"version":"1.0.0"}}}
```

```json
{"kind":"package-manifest","manifest":{"adapterTests":{},"declarationAdapters":{},"declarationProviders":{},"formatVersion":1,"name":"github.com/acme/contracts","nativeDependencies":{},"packages":{},"runtimeAdapters":{},"sourceDir":"src","version":"1.0.0"}}
```

`kind` is part of the checksum envelope, not an author-facing manifest field.
Serialize the envelope using [RFC 8785 JSON Canonicalization Scheme](https://www.rfc-editor.org/rfc/rfc8785).
Object keys sort recursively by UTF-16 code units. Arrays retain their order
after semantic normalization. Control characters use the JCS escape rules;
`<`, `>`, `&`, U+2028 and U+2029 remain literal Unicode. The model's only numeric
field is the integer format version. This contract does not require arbitrary
floating-point metadata or a general-purpose JCS API.

Hash these UTF-8 bytes with SHA-256, with no BOM or terminal newline. The checksum
is `sha256:` followed by 64 lowercase hexadecimal digits. The project example
above produces `sha256:431df3176b77dac8dab8850fee3082676e92118a4c51650f39bb6557d3b6fd09`.
The [contract corpus](../../fixtures/projects/package-metadata.json)
contains exact input, canonical-byte and checksum vectors, plus rejected inputs.

## Lock representation

`trb.lock` requires `formatVersion: 1`, `configChecksum`, `imports` and `packages`.
Empty mappings are objects. Each locked package requires a semantic `version`
and exactly one of these shapes:

| Kind | Required fields | Forbidden fields |
| --- | --- | --- |
| Local | Nonempty `path`, `manifestChecksum` | `source`, `revision`, `checksum` |
| Remote | Nonempty `source`, full lowercase 40-digit Git `revision`, `checksum` | `path`, `manifestChecksum` |

`dependencies` maps aliases to canonical names, and may be omitted or empty.
Import and dependency targets must exist in the lock. Checksums use the lowercase
SHA-256 representation above. Local manifest checksums cover metadata meaning;
remote directory checksums continue to cover source content under the existing
directory traversal and framing rules.

Writers use two-space indentation, LF line endings, one final newline, and the
same recursive key ordering and string escapes as JCS. Empty `dependencies` are
omitted. Hashing uses compact canonical envelopes independently of this readable
lock formatting. Invalid input fails before replacing an existing lock.
