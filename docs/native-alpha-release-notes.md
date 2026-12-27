TypeRB v0.5.0-alpha.6 pairs the Native compiler `trb` with the Go companion `trbg`.

## Work with related rows

Schema-locked SQLite models can declare `belongs_to` and `has_one`, preload direct associations and map columns to enums with `enum_column`. Queries can combine conditions with `or`, filter by arrays, remove duplicates with `distinct` and change every selected row with `update_all` or `delete_all`. Native, Go, Ruby and Bun output share this behavior. Generated Go can also run schema-locked MySQL models.

SQLite models now read String, Integer and enum values that another program stored as a BLOB. Keys stored as a BLOB still return `InvalidData`.

## Pass newtypes to the ORM and Jobs

ORM operations accept a newtype whose representation matches the column. A job's `perform` method can take an open newtype of `Boolean`, `Integer`, `Float` or `String`. Go, Ruby and TypeScript output now support programs that use newtypes.

## Performance

Native speeds up literal String searches, linked objects, small allocations, integer multiplication in loops and removing the first element of an Array. The Web server parses requests with fewer allocations and reuses an idle SQLite connection for single-row reads. Executables omit functions that the program never references.

## Changes in the Go companion

`trbg` now returns `InvalidData` when `update_all` or `delete_all` runs on an ordered, limited or otherwise modified query. Ruby and Bun output previously changed every matching row. Associations with a `nil` key have no related rows, and association scopes stay within their owner.

## Installation and scope

MySQL applications still need a Native adapter. This alpha does not establish full v0.5 compatibility.

Native archives include the compiler, QBE and the libraries used to build Native applications on Arm64 macOS and Linux. Native executable builds require the system C toolchain. Go source builds use Go, and Ruby and TypeScript execution use the selected runtime.

Use `brew install type-rb/tap/trb` or `brew upgrade type-rb/tap/trb` after the tap update. The matching `trbg` companion runs alongside it on Arm64 and x86-64 macOS and Linux. [Go companion release](https://github.com/type-rb/type-rb-go/releases/tag/v0.5.0-alpha.6)

See the [Native command guide](https://github.com/type-rb/type-rb/blob/v0.5.0-alpha.6/docs/native-cli.md) for the supported source operations and the [v0.5 transition contract](https://github.com/type-rb/type-rb/blob/v0.5.0-alpha.6/docs/native-transition.md) for the full release criteria.
