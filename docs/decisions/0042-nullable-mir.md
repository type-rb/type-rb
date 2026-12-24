# Nullable values in ordinary MIR

## Semantic ownership

Optional identities retain the exact payload type. Internal Nil is distinct
from Integer zero and Boolean false and cannot be authored as a type annotation.
`nullable_types.trb` owns assignability and common-type queries. Arrays and Hashes
recursively resolve their element/value types rather than enumerating nesting
levels. Unannotated collections with Nil and a different base type require
union support; they are not silently given an optional type.

`nullable_flow.trb` owns direct lexical and stable record-field facts. Each
binding replacement invalidates previous field facts. Facts apply to direct
nil-comparison branches, a short-circuit RHS, and the continuation after a
returning guard. Conditional/loop assignments do not export a precise assigned
value type to a parent path. Repeated bodies invalidate earlier facts for
bindings they replace, and loop-local shadowing does not invalidate an outer
binding. Compound conditions do not introduce additional narrowing beyond the
pinned reference contract. Class/callback and general pattern flow remain gaps.

Safe navigation evaluates its receiver once and lowers to ordinary typed
blocks. Only the present edge evaluates the member and authored arguments.
A Void call joins without a result; a value call joins a nullable result,
flattening an already optional member result. A nonnullable receiver uses the
ordinary member operation. These rules and parsed suffix boundaries also drive
the checked REPL evaluator; QBE does not inspect source or narrowing facts.

## MIR and representation

Four typed operations make absence, injection, nil testing and checked extraction
explicit. Their verifier checks operand availability, exact payload identity,
result type and operation shape. Extraction checks for nil at runtime, so a
forged control-flow assumption cannot turn into an unchecked pointer load.
Numeric optional widening maps a present Integer to Float through ordinary CFG
edges and leaves absence unchanged.

The private ABI uses zero for absence. A present String, Bytes, Array, Hash,
record, enum, class, interface, union or `Any` is already a pointer that is
never zero, so it is stored as its own word: injection and extraction copy the
pointer and the collector traces it like the nonnullable value. Newtypes and
literal types follow their representation. Integer, Float and Boolean have a
meaningful zero, and an elided function value can be represented by zero, so
those payloads, and any storage kind not listed here, use a managed one-slot
box with a traced descriptor when the payload is managed. `mir_nullable_direct`
is the single rule; emission, descriptors, and test comparison and inspection
all consult it.

A direct optional has no identity separate from its payload. Deep test equality
therefore handles absence and then applies the payload type's own rule: Arrays,
Hashes and class instances keep their identity shortcut, while records and
enums compare their fields even when both sides share one allocation. An
optional record holding NaN is consequently unequal to itself, like the
nonnullable record; Go output, where the optional is a separate pointer,
reports that one self-comparison as equal.

Shared liveness and root plans retain the payload and its owners in both forms.
Injection keeps its conservative allocation effect in MIR, so analyses do not
depend on the layout. Records, Arrays, Hashes, calls, returns and defaults keep
one word per optional value. Escape analysis and scalar replacement of the
remaining boxes are future MIR optimizations.

## Evidence and compatibility

Focused tests erase frontend metadata, reverse physical block order and force
collection before allocation/calls. Negative cases exercise stale binding and
field facts, malformed operations, unannotated Nil, unchecked member access and
immutable aliases. The ordinary CLI fixture and shared case registry also
exercise the REPL and retained values. Capabilities is generated from that
registry and keeps remaining gaps visible. The subsequent
[checked submission decision](0043-checked-repl-submissions.md) covers retained
REPL assignment flow and direct assignment display. Statement-control result
display and Hash separators still differ and remain explicit shared-case gaps.

The pinned Go reference accepts nullable numeric widening but omits a necessary
conversion in its typed IR. [TypeRB PR 692](https://github.com/type-rb/type-rb/pull/692)
corrects the generated targets and REPL. The isolated
`reference-compiler-fixed/nullable-numeric-widening.source` fixture tests this
correction without replacing the exact reference pin or changing existing
shared expectations. The separate
[loop-backedge bug](https://github.com/type-rb/type-rb/issues/693) in the reference
checker was fixed by [TypeRB PR 695](https://github.com/type-rb/type-rb/pull/695).
Native conservatively invalidates pre-loop facts for replaced bindings. These
reference fixes do not change the exact reference pin used by this integration.

The implementation remains readable by the immutable seed and snapshot v4.
New syntax is not yet used in compiler implementation sources. The ordinary
closure has 65 modules; exact recovery import boundaries and mutation controls
include every added dependency. Ordinary core/CLI fixed points and separate
recovery remain required before acceptance.
