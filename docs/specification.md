# TypeRB Specification Draft v0.3

Last updated: 2026-08-26

## 1. Language Goals

TypeRB is a class-based, statically typed language. Its compiler is implemented
in Go and targets Go, Ruby, and TypeScript.

Design principles:

- Keep the source concise while removing implicit behavior.
- Prefer explicit, simple, Go-like rules.
- Prefer one canonical spelling for each common operation. Add alternatives
  only when they express a meaningful semantic distinction or application
  experience demonstrates substantial value.
- Keep syntax and semantics consistent across transpile targets.

## 2. Project Target Modes

A project declares exactly one output mode in `trbconfig.jsonc`: `go`, `ruby`,
`typescript`, or `trb`. The `trb` mode produces machine-code executables with
the TypeRB runtime. Source files do not contain mode declarations. A standalone
CLI or editor session without a discoverable project configuration may select
a mode as session metadata; Go is the default. This selection does not create
another configuration source or change the source language.

Mode selection controls the output, target package ecosystem, and toolchain
integration. The concrete manifest and toolchain settings belong to the
[project configuration reference](configuration.md). An implementation may
build only some declared modes. It still loads, analyzes, formats, and lints a
project in any declared mode, and a command that needs a missing backend fails
explicitly. This implementation builds `go`, `ruby`, and `typescript`.

Source builds select static files with a list of project-relative
[`copyFiles` patterns](configuration.md#static-project-files). The default
selection is empty. Wildcards do not match a leading dot in a path component.
Each pattern must match at least one eligible file. A selection that conflicts
with a generated path is an error.

Mode never changes TypeRB grammar or relaxes its portable type rules. The same
source syntax has the same meaning in every mode. Target-specific APIs,
framework integration, native escape syntax, and compatibility behavior are
available only through an explicit `trb/platform/<mode>/*` import; selecting a
mode by itself does not enable them.

Portable packages may expose cancellable operations without adding a context
or `async` parameter to TypeRB source. Whole-project analysis forwards a hidden
execution scope through the generated call graph, including interface methods
and function values. Request disconnects and middleware deadlines cancel that
scope; generated control-flow checkpoints and supported native APIs observe it.
The scope belongs to backend lowering, is absent from the source type system
and typed IR signatures, and must not create mode-dependent source semantics.

## 3. Core Syntax and Semantics (Confirmed)

### 3.1 Declarations and Style

- TypeRB source files use UTF-8. An invalid byte sequence is a syntax error
  before tokenization, formatting, or semantic analysis.
- Class-based language.
- Method declaration keyword: `def`.
- Block terminator: `end`.
- Parentheses are never omitted in ordinary calls. Portable iterator blocks
  use `values.each do |value| ... end` syntax.
- Functions and methods with an explicit return type must return a value on
  every reachable path. Final expressions are not implicit returns.
- An ordinary expression statement evaluates its expression once and discards
  its value. The standard `Result` required-use rule still rejects discarded
  Result values.
- Complete `if` flow and exhaustive enum or union `case` flow can satisfy the
  return rule. A return inside a loop alone does not prove that the function
  returns because initial loop analysis is conservative.
- A terminal unresolved expression enabled by an explicit Ruby-native import
  delegates its return behavior to Ruby and is outside this portable check.
  Known TypeRB expressions do not gain implicit return behavior from that
  import.
- No explicit `void` type notation (Go-like). Methods with no return value omit
  the return type and may fall through or use a bare `return`. Fallthrough is
  the recommended terminal style; `trb/omit-terminal-void-return` reports and
  safely removes a redundant final bare `return` without changing language
  validity or formatter output.
- Parameters have the two regions `positional-only | * | named-only`. A bare
  `*` begins the named-only region. Named argument syntax binds only that
  region; it cannot name an ordinary positional parameter.
- Parameters use the canonical declaration order: required positional,
  positional with defaults, bare `*`, required named-only, then named-only
  with defaults. Named arguments may be written in any order, after every
  positional argument.
- A default is evaluated only when its argument is omitted. Explicit argument
  expressions are evaluated left to right at the call site; the selected
  callee then evaluates omitted defaults in declaration order at entry. A
  default may reference only earlier parameters. An overriding implementation
  owns its own defaults.
- Unknown or duplicate labels, a missing required argument, a named use of a
  positional-only parameter, and a positional argument after a named argument
  are compile-time errors.
- Interface parameters cannot have defaults. Interface implementation and
  inherited instance-method override require equivalent call signatures:
  positional order/type/presence and the unordered named-only
  label/type/presence set must match. Positional source names, named-only
  declaration order, and default expressions do not participate.
- A `def` or `fn` parameter is an immutable binding by default. Prefix its
  name with `mut`, such as `def advance(mut value: Integer)`, when the
  implementation must reassign it or use it for a destructive operation.
  Parameter mutability is local to the implementation: it is not `inout`, is
  not part of a function type or call signature, and does not participate in
  interface or override matching. Interfaces reject `mut` because they declare
  no implementation binding.
- Portable parameter rest forms and call splats are not supported. `fn`
  values and first-class function types remain required-positional only.
- Payload enum variant declarations use the same
  `positional-only | * | named-only` regions. Every payload field is required,
  and variant construction follows the same positional and label binding and
  source evaluation-order rules as an ordinary call. Payload fields are data
  rather than implementation bindings and cannot be declared with `mut`.
- Record construction labels are field labels and remain separate from method
  parameters.
- Outside `()`, `[]`, and `{}`, `;` is equivalent to a newline between
  complete statements. This is common syntax in every mode, so compact input
  such as `class Empty; end` has the same meaning as its multiline form.
- `trb fmt` expands top-level `;` separators into canonical lines. Semicolons
  inside opaque literals and the compact iterator form
  `values.each { |value| puts(value); puts(value) }` remain intact.

#### Callable names ending in `?` or `!`

- A function or method name may end in one `?` or `!`. The suffix is part of
  the source-level name and is preserved in the AST, typed IR, diagnostics,
  imports, completion, interface checks, and inheritance.
- A callable suffix is a naming convention only. `?` does not imply a Boolean return
  type, and `!` does not imply mutation, failure, exception behavior, or
  `Result` propagation. Those properties remain explicit in the signature and
  implementation.
- Ruby output retains the source spelling. Backends whose ordinary identifiers
  cannot contain the suffix encode the complete UTF-8 source name in a
  compiler-reserved namespace. This makes the lowering deterministic and keeps
  distinct TypeRB names from silently colliding. Encoded target names are a
  compiler implementation detail rather than a target-language API contract.

#### Function values

- `fn(parameters) ... end` creates a first-class, lexically scoped function
  value. Every parameter has an explicit type. An absent return annotation
  means no return value; a non-Void function uses `: Type` and must return that
  type on every reachable path.
- A function literal may appear directly in an expression, including a call
  argument, collection element, or constructor field value. Its `end` closes
  only the function body; following arguments and enclosing delimiters retain
  their ordinary meaning.
- Function types are written `(ParameterType, ...) -> ReturnType`. `Void` is
  permitted in a function type, for example `(String) -> Void`, but remains
  omitted from the corresponding `fn` declaration. Function types may be used
  directly as type arguments, including `Array<() -> Void>` and
  `Hash<String, (Integer) -> String>`, without declaring an alias.
- A local or explicitly imported TypeRB top-level function can also be used as
  a value by its name, including an import alias. Its required positional
  parameter types and return type determine its function type; a binding such
  as `callback := calculate` retains that signature. Lexical bindings take
  precedence over a same-named top-level function. Generic functions and
  declarations with defaults or named-only parameters require an explicit
  typed `fn` wrapper that performs the desired call.
- A nullable function value must be narrowed to its non-null function type
  before it is called, just like other nullable values.
- Calling a function value evaluates and retains that value before evaluating
  its arguments from left to right. Argument effects cannot replace the selected
  function by reassigning its binding or its containing field or collection.
- `Void` is the compiler's no-result type, not a source value type. It is valid
  only as the return type of a function type. A Void expression may be used as
  a standalone statement but cannot be initialized, assigned, passed,
  returned as a value, stored in a collection, or consumed by another
  expression. `Unit` is the ordinary storable no-payload value.
- A function value that may return a recoverable error declares an ordinary
  `Result` return, such as `fn(): Result<User, LoadError> ... end`. Its type is
  written `() -> Result<User, LoadError>`. Prefix `try`, postfix `catch`, and
  exhaustive `case` use the same Result rules as named functions.
- A function value owns `return` statements in its body. It may capture outer
  lexical bindings, while ordinary immutability and `mut` assignment rules
  continue to apply to captured values. A nullable mutable binding, or a
  readonly field reached through a replaceable binding, must be narrowed inside
  the function body before use as non-null. A proof at function creation does
  not survive later replacement of the captured binding. Immutable binding
  proofs and immutable readonly paths remain available.
- Function values take required positional parameters in the initial syntax;
  defaults, named-only parameters, rest parameters, call blocks, and generic
  lambda parameters are not accepted. Their parameter bindings are immutable
  by default and may use the same `mut name: Type` spelling as `def`.
- The compact spelling uses the ordinary statement separator rather than a
  second lambda syntax: `double := fn(value: Integer): Integer; return value *
  2; end`. `trb fmt` expands it to the canonical multiline form.
- TypeScript alone may lower a function value to an `async` callback when its
  body reaches a Promise-based platform API. Suspension remains a backend
  implementation detail rather than TypeRB syntax. A Result-returning function
  value has an explicit portable boundary and may suspend with a non-Void
  success value. A pure suspending function value with another non-Void result
  remains rejected until a higher-order suspension contract is available.

#### JSX expressions

- JSX is structured shared grammar represented in the syntax AST and typed IR.
  Its element types and runtime meaning come from an explicitly imported JSX
  provider; JSX without a provider is rejected.
- The initial provider is `trb/platform/typescript/react`. It is a TypeScript
  platform package and emits ordinary TSX for the React toolchain. This target
  boundary does not make the grammar itself React- or TypeScript-specific.
- Within JSX only, a lowercase name is an intrinsic element and an uppercase
  name is a component reference. This rule does not change ordinary TypeRB
  function or constant naming.
- A component may be a checked member of another imported component, such as
  `Table.Row` or `Sidebar.Item`. Package-owned declaration adapters declare
  these compound component members and their props; generated TSX retains the
  member expression unchanged.
- JSX attribute names retain their source spelling. The compiler does not
  translate names such as `className` or `onClick` to or from snake case.
- A JSX provider may declare checked intrinsic attributes. The initial React
  provider distinguishes mouse, change, form, and keyboard callbacks and maps
  their event objects to the corresponding React and DOM types.
- A TypeRB component returns the provider's node type. It accepts either no
  parameters or one record parameter; that record defines its checked props.
  Unknown, missing, duplicate, and incompatible component props are errors.
- Text, numbers, Booleans, nullable values, provider nodes, and recursively
  renderable arrays and unions may be JSX children. Other values are rejected.
- `trb fmt` prints returned JSX directly after `return` without adding
  parentheses. It recursively indents structure-only element and embedded
  expression children, while preserving text-bearing elements inline so
  formatting does not change provider-visible text whitespace.

### 3.2 Typing

- Parameter/type annotation form is `name: Type`.
- Local variable initialization uses `:=`.
- Type inference is enabled for `:=`.
- Explicit type with initialization is allowed: `x: T := expr`.
- A lowercase binding at source-module top level keeps that module's storage
  when referenced from a function, method or closure. A local declaration with
  the same spelling does not change earlier references, including a closure
  created before that local declaration. Separate source modules retain
  independent bindings. Ordinary `mut` and readonly rules still apply.
  Calls invalidate nullable and field narrowing for visible mutable top-level
  bindings; establish a fresh guard after a call that may replace the value.
- The same storage rule applies to lowercase bindings directly inside a module
  declaration. Their identity includes the enclosing namespace and source module;
  nested or reopened namespaces and method-local shadowing preserve that identity.
  Calls also invalidate narrowing for visible mutable namespace bindings.
- Reopening a module in the same source file extends its existing namespace,
  including the members and nested types visible to importers. Initializers
  still execute in source order. Same-named modules in different source files
  have distinct declarations and runtime storage in every output mode.
- A reference checked as a named function retains that declaration when a later
  binding uses the same spelling. This includes earlier function bodies,
  default arguments and closures, as well as retained REPL submissions and
  explicit replay. References after the binding use its value instead.
- `nil` by itself cannot infer a binding type. `x := nil` is a compile error;
  use an explicit nullable annotation such as `x: String? := nil`.
- `Nil` and `Void` are internal compiler types rather than ordinary source
  annotations. `Void` may appear in source only in function-return position,
  such as `() -> Void`.
- Type names are case-sensitive. Portable built-in type names use exactly one
  source spelling: `Any`, `Boolean`, `Integer`, `Float`, `String`, `Bytes`,
  `StringBuilder`, `Array`, `Hash`, `Range`, and `Iterable`. Target-language
  spellings and shorthand aliases such as `bool`, `Int`, `int`, `number`, and
  `Map` are not TypeRB type names. Every other type reference must name a type
  parameter, a declaration in the project, or an explicitly imported type.
- A value identifier must resolve to a lexical binding, constant, current
  declaration member, or imported value. Otherwise it is a compile-time error
  at that identifier; an enclosing expression does not infer `Any` from the
  missing name.
- Integer literals use the portable exact range
  `-9007199254740991..9007199254740991`. A literal outside that range is a
  compile error in every mode rather than a target-dependent rounded value.
- Every runtime `Integer` uses that same range. Checked arithmetic and
  compiler-owned ingress adapters reject an out-of-range result or value with
  the runtime failure `Integer is outside the portable range`. This includes
  String and JSON conversion and ORM reads. Handwritten native code is
  responsible for honoring the same contract when it constructs a typed
  `Integer`. A generated native adapter
  that exposes Integer values must apply the same boundary check; the current
  String-envelope runtime adapter does not expose Integer directly.
- `Float` is IEEE 754 binary64. A source Float literal must be finite and fit
  binary64; overflow is a compile error, while underflow rounds to signed zero.
  Runtime arithmetic may produce positive or negative infinity and NaN. These
  values are ordinary `Float` values, not `Integer` values, and have no source
  literal spelling in the current grammar.
- A double-quoted String may embed `#{expression}`. Every interpolation
  expression must have the non-nullable `String` type after transparent alias
  expansion. Nullable Strings, `Any`, numeric and Boolean values, collections,
  enums, newtypes, and other user-defined values are rejected rather than
  inheriting a target runtime's implicit String conversion. Convert a value
  explicitly, for example with `value.to_s()`, before interpolation.
- A single-quoted String is also a String of any length, including the empty
  String. It does not interpolate. It validates character escapes such as `\n`
  and `\u65e5`, and `\'` represents a literal apostrophe. Its value
  is identical in Go, Ruby, and TypeScript modes.
- In a double-quoted String, `\#` produces a literal `#` and prevents it from
  starting interpolation. For example, `"\#{name}"` contains the text
  `#{name}` without evaluating `name`. Escapes are consumed left to right:
  `"\\#{name}"` contains one backslash followed by the interpolated String.
  Escape decoding never starts another interpolation pass. Undefined escapes,
  including `\{` and `\q`, are compile-time errors in every mode, both in plain
  Strings and in literal segments surrounding interpolation. REPL evaluation
  follows the same rule.
- In printed arrays, including nested arrays, `puts` and `IO.puts` display
  each String as a double-quoted TypeRB literal. Use `\"`, `\\`, `\n`, `\t`,
  `\r` and `\#{`. Use four-digit `\uXXXX` escapes with lowercase hexadecimal
  digits for all remaining C0 and C1 controls, DEL, U+00A0, U+200B, U+FEFF,
  U+2028 and U+2029. Other characters, including Japanese text, emoji, `#$`
  and `#@`, remain literal. Direct String output and JSON use their own rules.
- Portable Symbol spellings such as `:ready`, `:"a b"`, and `:'a b'` produce `String`
  values. Keyword names stay literal: `:if` is the String `"if"` and does not
  open a conditional or extend REPL input. A double-quoted Symbol uses the same
  validated escapes as a String; a single-quoted Symbol uses the validated
  single-quoted String escapes. Neither spelling evaluates `#{...}`. Ruby-native
  syntax keeps its explicit target-language Symbol representation.

#### Aliases and nominal newtypes

- `alias Name = Target` declares a transparent type shorthand. A generic alias
  uses `alias Name<T> = Target<T>`. Assignment and member checking expand the
  alias while diagnostics, completion, imports, and generated signatures may
  retain its authored name.
- `newtype Name = Representation` declares a nominal type. Its representation
  may be any concrete, fully instantiated type, including
  `Array<ProductId>`, but the representation must not itself be nullable.
  Generic newtype declarations such as `newtype Id<T> = T` are not supported.
- Construction is explicit with `Name.new(value)`, and public `value()` returns
  the representation. After ordinary argument type checking, generated `new()`
  is infallible and performs no user-defined domain validation.
- A declaration may append `do ... end` to define class and instance methods.
  A body is optional and does not itself change construction policy. Within
  an instance method, `self` has the nominal type and `value()` unwraps it.
  No other representation members are forwarded. The generated names `new`
  and `value`, and class-style `initialize`, cannot be defined by source.
  Newtype bodies contain only methods, comments, and the construction directive
  described below, not fields, inheritance, or arbitrary initialization code.
- `private new`, written once before any method in the body, closes raw
  construction to that same lexical newtype body, including nested lexical
  blocks. Same-module or same-package code has no additional construction
  authority. The directive does not change `value()` visibility or the ordinary
  `_name` rule for authored private methods. External completion omits raw
  `new`. The type author exposes ordinary factories, commonly returning
  `Result<Name, Error>` or `Name?`; there is no implicit validation hook.
- A closed newtype requires a recursively immutable representation: scalar
  values, String, Bytes, Ranges, and recursively immutable records, enums,
  newtypes, nullable fields, and unions. Arrays, Hashes, StringBuilder,
  function values, `Any`, classes, and interfaces are rejected, including when
  nested in another value. This prevents mutation through aliases or public
  `value()` from invalidating a previously checked value. The compiler checks
  construction access, not the author's domain validation logic.
- Ordinary parameters, returns, assignments, collection elements, and record fields do
  not implicitly convert between a newtype, its representation, or a different
  newtype with the same representation.
- Optionality is applied outside the nominal type as `Name?`. Rejecting a
  nullable representation keeps an erased backend representation from
  conflating a wrapped `nil` with absence of the newtype value.
- `==` and `!=` accept two values of the same newtype only when the recursively
  expanded representation supports portable equality. Ordering, arithmetic,
  indexing, iteration, and other representation operations require explicit
  `value()` or an authored method. Equality is not overridable.
- A package declaration may mark a typed serialization or persistence
  parameter as a representation boundary. At that boundary only, a newtype is
  checked through its recursively expanded representation. JSON codecs,
  `trb/web` binding, Jobs payload generation, and ORM column-value parameters
  use representation metadata rather than checker logic tied to those package
  names.
- Boundary direction matters. Outgoing values may project closed newtypes to
  their representations. Generic incoming plans must not construct a closed
  newtype, even inside a record, enum, collection, alias, or open newtype.
  JSON decode, Web binding, Job input, and native or provider input reject such
  uses at compile time, rather than invoking a guessed factory or raw `new`.
  Decode an explicit representation DTO and call the domain factory in source.
  Declaring a closed type and using it only for outgoing values is valid.
  Native returns, values, property reads, and callback parameters follow the
  same direction rule; a callback passed outward has incoming parameters and
  an outgoing result. Providers receive the construction policy and must not
  expose an automatic incoming representation for a closed type.
- Typed IR retains construction, unwrapping, nominal owner and member identity,
  and representation metadata. Go, Ruby, and TypeScript backends may erase the
  physical wrapper; target-native code is not a source-level nominality
  or unforgeability guarantee. Custom members are statically selected and
  lowered to nominal-owner helpers, including in the REPL; they are not added
  to the representation's native prototype or class.

#### Path values

- `trb/std/path` exports String-backed `Path` and closed `RelativePath`
  newtypes, with the peer `RelativePathError` enum. `Path.new(String)` is an
  infallible exact wrapper; it does not validate, normalize, access the
  filesystem, or change relative text into absolute text. Both newtypes use
  representation equality, not filesystem identity.
- `RelativePath.parse(String)` returns `Result<RelativePath, RelativePathError>`
  and preserves accepted text. Its host-independent slash-component grammar
  rejects empty input/components, `.`/`..`, NUL, backslash, and colon.
  Backslash and colon are excluded to avoid alternate separators, drive prefixes,
  and stream syntax. Filename policies such as reserved device names, trailing
  dots/spaces and display-safe characters belong to the application or host,
  not this value type. Parsing does not guarantee creation on every filesystem.
- `RelativePath#join(RelativePath)` composes validated paths infallibly;
  `child(String)` validates a single component and returns a Result.
  `parent()` returns `RelativePath?`, with `nil` for a one-component path.
  Root is not an empty relative value. Both path types expose `to_s()`.
- `Path#join(RelativePath)` uses the target host's separators, preserves the
  parent text exactly, and retains Windows drive-relative and POSIX double-root
  semantics. It performs no filesystem access or lexical cleaning and grants
  no containment guarantee. The method requires a host runtime; explicit
  TypeScript browser builds reject it without rejecting the pure value APIs.
  The REPL uses its evaluator host, independently of code-generation mode.
- Path methods obey ordinary nominal receiver, argument evaluation, nullable
  safe-navigation, Result must-use, and closed-newtype representation-boundary
  rules. There is no static `Path.join` mirror or automatic inbound factory.

#### Fresh empty mutable collections

- An unannotated `mut values := []` or `mut values := {}` starts with a
  pending collection type. The first later statement in the binding's lexical
  statement sequence that constrains the collection is its inference region.
  A statement that only observes the collection, such as `values.empty?()`,
  does not end the pending state.
- All statically checked writes in that one statement contribute, including
  writes nested in its `if` or `case` branches, iteration blocks, call blocks,
  and literal `fn` bodies. Array elements and Hash values use the same common
  type and union normalization as non-empty literals. A fully typed assignment,
  argument, or return context instead supplies the exact collection type.
- The type is fixed after that statement. A later statement must conform and
  never widens the collection. Branches join into one collection type; they do
  not retain separate flow-sensitive Array or Hash types.
- A syntactically present callback body participates even when the callback may
  execute later. The implementation body of a separately named function or
  method never constrains a caller's pending collection; only its declared
  parameter or return signature can do so.
- A pending collection that reaches an untyped boundary, is aliased without a
  concrete collection context, or remains unresolved at the end of its lexical
  scope is an error and requires an explicit annotation. Interactive top-level
  REPL bindings may remain pending across submissions and are refined when a
  later submission supplies their first constraint.
- Hash keys do not use value-union inference. The first write fixes one
  homogeneous, non-nullable `String` or `Integer` key type for the entire Hash;
  another key type in the same inference region is an error. Hash values still
  use common-type and union inference.

#### Union types

- `A | B` is a portable union type. Unions are flattened, duplicate
  alternatives are removed, and their displayed order is deterministic.
- Collection inference first retains an equivalent type, then selects the most
  specific type available through safe implicit conversion, and otherwise
  constructs a union. Because Integer widens safely to Float,
  `Integer | Float` normalizes to `Float` rather than remaining a union.
- A value is assignable to a union when it is assignable to one of the union's
  alternatives. A union is assignable to another union only when every source
  alternative is accepted by the target. A union does not implicitly narrow
  to one alternative.
- A common instance data field may be read through a union when every
  alternative exposes that field with the same storage kind. Assignment to
  that field requires a mutable receiver binding and a writable class field
  with an equivalent type in every alternative. A readonly field in any
  alternative, or differing field types, requires narrowing the receiver
  before assignment. These rules also apply to compound assignment. The
  receiver is selected once before evaluating the right-hand side, so a
  right-hand-side effect that rebinds the union cannot redirect the store.
- Direct operators and receiver methods are not selected from a union. Code
  must first narrow the value with an exhaustive type case. The initial
  portable type patterns are non-nullable Boolean, Integer, Float, and String:

```trb
def describe(value: Integer | String): String
	case value
	when Integer(number)
		return number.to_s()
	when String(text)
		return text
	end
end
```

- A type pattern binds exactly one narrowed value. The exact `_` discards it,
  while `_name` follows the ordinary readable unused-binding opt-out rule.
  Without `else`, every union alternative must be handled exactly once. An
  `else` handles the remaining alternatives.
- More complex values may be retained in a union and passed through compatible
  annotations or `Any`, but type patterns for nullable, collection, enum,
  record, and class alternatives are staged until one runtime test model is
  specified across all backends.

#### Nullable narrowing

- Comparing a nullable lexical binding directly with `nil` narrows the
  non-`nil` path. `value != nil` narrows the matching `if`, `elsif`, or `while`
  body; `value == nil` narrows the unmatched `elsif` and `else` paths. The
  operands may be written in either order.
- Short-circuit Boolean evaluation carries the same fact into the right-hand
  side. Both `value != nil && use(value)` and `value == nil || use(value)` can use
  `value` as non-nullable in `use(value)`.
- In a true `&&` condition or a false `||` condition, both operands hold
  the corresponding truth value. Their narrowing facts combine, including for
  stable fields. Negation swaps the true and false paths. A path that may
  skip an operand cannot assume its facts. Writes and calls on the right
  invalidate earlier facts under the same rules as sequential statements.
- A guard without `else` narrows the following statements when every matching
  branch returns. For example, after `if value == nil; return fallback; end`,
  `value` has its non-nullable type.
- Plain reassignment is checked against the binding's declared nullable type,
  then gives subsequent statements in that control-flow path the assigned
  value's precise flow type. Assigning a non-null value of the declared base
  type therefore preserves non-nullability without another `nil` check;
  assigning `nil` gives the path type `Nil`. A conditional, loop, or callback
  does not export that assignment fact to a parent path that may not execute it.
  Compound assignment does not establish a new nullable flow fact.
- After a conditional region, bindings that a branch may replace lose their
  earlier narrowing, including stable field facts derived from a replaced
  receiver. Each branch is checked with its own entry facts before that join.
  Unchanged bindings and distinct shadowing declarations retain their facts;
  returning-guard promotion still applies to the continuing path.
- Once a closure can replace a mutable lexical binding, calls discard earlier
  narrowing for that binding and stable fields reached through it. The checker
  conservatively allows for aliased, stored and forwarded callbacks; it does not
  infer per-callee replacement effects. The same rule applies at conditional,
  short-circuit and catch joins and across loop backedges. A fresh guard or
  assignment after the call can establish a new fact. Closure construction alone
  does not replace the binding, and immutable bindings, unrelated mutable bindings
  and captures used only for reading retain their facts.
- Before a repeated body is checked, facts for bindings it may replace are
  discarded, including facts about stable fields of a replaced receiver. A
  `while` condition or a fresh guard in the body may establish a new fact for
  each iteration. The old fact is also unavailable after the loop. Bindings
  that the body does not replace retain their facts; block parameters and local
  declarations do not invalidate unrelated outer bindings of the same name.
- A direct nullable data field may also narrow when its receiver is a stable
  lexical binding and the field cannot change: record fields are always
  stable, and class fields must be declared `readonly`. Reassigning the
  receiver invalidates every field fact derived from it. Imported record and
  class fields retain the same stability metadata.
- Mutable class fields, indexes, calls, and paths through mutable fields are not
  assumed to produce the same value when evaluated again. Typed IR records
  each nullable unwrap explicitly so Go, Ruby, TypeScript, and the REPL use the
  same checked flow facts.

See [ADR 0010](decisions/0010-assignment-based-nullable-narrowing.md) for the
declared-type and flow-type split.

#### Safe navigation

- `receiver&.member` and `receiver&.method(arguments)` use Ruby-shaped safe
  navigation. The receiver is evaluated exactly once. When it is `nil`, the
  member or method is not evaluated, call arguments are not evaluated, and the
  expression produces `nil`.
- When a nullable receiver is present, it is narrowed to its non-nullable type
  for member selection and the call. A value result `T` therefore becomes
  `T?`; an already nullable result remains nullable. Safe navigation on a
  statically non-nullable receiver has the ordinary member or call result type.
- A `Void` method remains statement-only: safe navigation may skip the call but
  does not turn `Void` into a value. If the present branch has the internal
  `Never` type, the only completing outcome is `nil`, so the safe expression
  has the internal `Nil` type.
- Portable collection blocks preserve the same safe boundary: use
  `values&.each`, `values&.map`, `values&.sort_by`, and the other supported
  iteration operations. An absent receiver skips the block and the operation's
  arguments, including `each_slice` size, `reduce` initial value and
  `concurrent_map` limit. A value-producing operation has a nullable result;
  statement-only iteration remains `Void`. Ordinary iteration of a nullable
  receiver requires explicit narrowing or `&.`.
- For indexed iteration, place safe navigation before the operation:
  `values&.each.with_index` or `values&.map.with_index`. The `with_index`
  modifier itself uses ordinary member syntax; `each&.with_index` is rejected.
- Go, Ruby, TypeScript, and the REPL preserve the same receiver-once and
  argument-laziness rules. No backend substitutes a zero value for `nil`.

#### Literal types and discriminated unions

- An explicit Integer or String literal may appear in a type position, for
  example `status: 201` or `kind: "created"`. It constrains that value to the
  one written literal. A literal value widens safely to its ordinary
  `Integer` or `String` type; an arbitrary scalar does not narrow implicitly to
  a literal type.
- Literal types may form unions such as `200 | 404`. A scalar alternative
  subsumes its literals, so `200 | Integer` normalizes to `Integer`. Nullable,
  array, and generic modifiers are not accepted on a literal type.
- `case` accepts explicit Integer and String values. A case over an ordinary
  scalar may be open and normally uses `else`; a case over a literal union is
  exhaustive and may omit `else` after handling every alternative. An open
  statement with no matching branch and no `else` continues after the `case`.
- One literal branch may list multiple comma-separated values, such as
  `when "index", "show"`. The values share one body. Enum and union patterns,
  including payload bindings, use separate `when` branches.
- A union of records or classes exposes a data member only when every
  alternative exposes that member through the same storage model. The member
  type is the normalized union of the alternative field types. This rule does
  not select methods from a union.
- When such a common member has a literal type in every alternative, a case on
  `binding.member` narrows the complete lexical `binding` in each branch.
  Record fields are immutable discriminants. A class field must be declared
  `readonly`; imported fields retain their exported readonly flag.
- Alternatives may share a discriminant. That branch retains their union
  rather than choosing one arbitrarily. An `else` branch, when present, narrows
  to the unhandled alternatives.

```trb
record CreatedResponse
	status: 201
	body: String
end

record InvalidResponse
	status: 422
	body: Array<String>
end

alias CreateResponse = CreatedResponse | InvalidResponse

def body_text(response: CreateResponse): String
	case response.status
	when 201
		return response.body
	when 422
		return response.body[0]
	end
end
```

Literal types are compile-time constraints rather than new runtime scalar
representations. TypeScript output retains them in generated types. Go and
Ruby erase them to the corresponding scalar while typed IR preserves the
discriminant and Go lowers erased-union field access through checked type
switches.

#### Indexes, ranges, and subsequences

- Array and String single-element access uses `value[index]`. Nonnegative
  indexes are zero-based from the start, while negative indexes count from the
  end (`-1` is the last element). An index that remains outside the collection
  after this normalization fails at runtime. String indexing counts Unicode
  code points rather than encoded bytes.
- The safe single-element form is `value.try_fetch(index)`, returning a
  structured `IndexLookupError` with the originally requested index. It uses
  the same negative-index normalization. Array and String do not provide a
  second strict `fetch` spelling.
- Subsequence access uses `value.slice(range)`. `value[range]`,
  `slice(start, length)`, and a one-argument tail slice are not part of the
  initial language. `try_slice(range)` is the safe counterpart and returns a
  structured `SliceRangeError`.
- Both `start..finish` and `start...finish` are accepted. Bounds must be
  nonnegative, ordered, and within the collection. The exclusive
  `size...size` range is a valid empty slice; an inclusive finish always names
  an existing element. Array slices return a new shallow Array.
- Array `slice`, `try_slice`, `try_fetch`, value queries, `push`, `unshift`,
  `concat`, and `join` retain the receiver once before evaluating their arguments,
  then inspect that Array's current storage. Argument
  effects can grow, shorten or update the retained Array; rebinding the original
  variable does not redirect the lookup. Bounds failures describe the retained
  Array after those effects.
- A Range literal evaluates its start and then its end exactly once, retaining
  each endpoint value before evaluating the next expression.
- An authored Range type must be `Range<Integer>` (or use an alias resolving to
  `Integer`); a bare `Range` or another element type is rejected during checking.
- Range values retain their bounds and inclusivity through variables and
  function boundaries. Converting `Range<Integer>` to `Iterable<Integer>`
  retains the bounds without enumerating or copying the sequence. Each iteration
  starts at the beginning, including after an earlier iteration exits. Array
  conversion retains the original Array reference: mutations before the next
  iteration are visible, while rebinding the original variable does not replace
  the retained source. These conversions do not change slice semantics.
  `range.to_a()` materializes those values as a new `Array<Integer>`; a
  reversed Range materializes an empty Array.
- Range and `Iterable` `each`, `each.with_index`, and `each_slice` evaluate the
  receiver once and consume values incrementally. `each_slice` allocates only
  the current batch; its size is evaluated once before iteration, including
  for an empty Range. Loop transfers retain their ordinary lexical owners.
  REPL Range and `while` iteration have no fixed iteration-count limit and
  remain interruptible through evaluation cancellation.
- Array `each` and `each.with_index` retain the receiver reference once and
  advance an index from zero, reading the current length and element before
  each block invocation. Appended elements are visited, including after storage
  reallocation; shrinking can end the loop earlier. Replacing elements is
  visible, and removing or inserting earlier elements can shift which value
  occupies the next index. Rebinding the receiver variable does not retarget
  the active iteration. Array-backed `Iterable` and the REPL follow the same
  rule.
- `each_slice` groups streamed values using the requested size, fixed once for
  the call. Each batch is a fresh shallow Array. Changes to the source after a
  full batch are visible to subsequent consumption. Once the source has ended,
  a final partial batch is delivered at most once; mutation in that final block
  does not restart the exhausted iteration. No initial collection-size hint
  changes the requested batch size.
- Array `index(value)` returns the zero-based position of the first value that
  is equal under portable `==`, or `nil` when no value matches.
- Array `include?`, `index`, and `count` retain the receiver once and evaluate
  the target argument once before inspecting the Array. Mutations performed
  by the argument are visible, including growth and shrinking through another
  alias. Rebinding the receiver variable does not replace the retained Array.
- String `index(substring)` and `rindex(substring)` search literal substrings
  and return a code-point position as `Integer?`. They return `nil` when the
  substring is absent. An empty substring is found at position zero for
  `index` and at the String size for `rindex`.
- An Array value has reference identity. Assigning it to another binding or
  passing it as an argument preserves that identity instead of copying the
  outer Array. Element assignment and destructive operations such as `push`,
  `unshift`, `pop`, and `shift` are therefore visible through every alias,
  including a caller whose Array is held by a `mut` parameter. This rule also
  applies when growth requires a backend to reallocate its native storage.
- Rebinding and Array mutation are distinct. `values = other` changes only the
  selected binding, so rebinding a `mut` parameter never replaces the caller's
  binding. An operation documented as returning a new Array, including `dup`,
  slicing, transformation, sorting, `uniq`, and `concat`, creates a distinct
  outer Array; its elements remain shallowly shared where their own types have
  reference identity.

Array element assignments evaluate the receiver and index once, left to right,
then normalize negative indices and check bounds before evaluating the RHS.
They retain that Array and nonnegative position. Compound assignments read the
old value before the RHS; Boolean `&&=` / `||=` skip both the RHS and the write
when short-circuited. Every performed write checks the retained position against the
Array's current length and uses its current storage. It never renormalizes the
negative index or automatically extends the Array. Failure leaves earlier side
effects intact. This rule fixes a position, not the identity of an element
moved by `shift`, `unshift`, or reordering. See
[ADR 0014](decisions/0014-stable-array-assignment-positions.md) for nested
receivers, failure order and examples.

### 3.3 Access Rules (Private)

- Private class/method names must start with `_`.
- External access to private members is forbidden and must be a compile-time error.
- A module may call its own private methods through its declaration name;
  selecting that private method from outside the owning module is rejected.

### 3.4 Instance Variables

- Instance variables are declared at class scope (TypeScript-like), not implicitly introduced inside `initialize`.
- Instance variable names use `@name`.
- Private instance variables use `@_name`.
- Zero-value initialization is not adopted initially.
  - Therefore, initialization must be explicit (e.g., in `initialize`).
  - Every normally completing constructor path, including an early `return`,
    must initialize every declared field. Branches contribute only assignments
    made on all continuing paths; a loop or iteration body alone does not prove
    initialization because it may execute zero times.
  - A field cannot be read before it is initialized. Compound assignment reads
    its previous value and therefore cannot serve as the first initialization.
    Declaration defaults are checked in field order before the initializer body.
  - Before all fields are initialized, code may read an already initialized
    field directly, but may not pass, alias, capture or call an instance method
    on `self`. A deferred function body does not initialize the outer receiver.

### 3.5 Assignment Rules

- `:=` introduces an immutable local binding. It cannot be rebound or used as
  the receiver of a destructive collection operation.
- `mut x := expr` introduces a mutable local binding. `mut` is required for
  later `=`/compound assignment and destructive operations such as
  `values.push(item)`, `values.shift()`, or their package forms.
- A readonly reference cannot be made mutable merely by assigning it to a new
  `mut` binding.
- A non-nullable value is assignable to the corresponding nullable type. The
  typed IR records this conversion explicitly so pointer-based backends do not
  expose their representation through portable semantics.
- A non-nullable `Integer` is assignable to a non-nullable `Float`. The checker
  records this widening explicitly and typed IR lowers it in initializers,
  assignments, arguments, record and enum payloads, defaults, and returns.
  The same widening applies from `Integer?` to `Float?`: `nil` stays `nil`,
  a present Integer becomes a present Float, and the source is evaluated once.
  `Float` does not narrow implicitly to `Integer`.
- Function and method parameters are immutable bindings unless their
  declaration uses `mut`. The marker controls the implementation binding only;
  it does not write a reassigned value back to the caller. Iterator and call
  block parameters retain their current mutable binding behavior until an
  explicit block-pattern and ownership decision is made. Class fields use
  their existing `readonly` modifier instead of `mut`.
- `@ivar := expr` is disallowed; instance variables use declared fields and `=` updates.
- The REPL appends ` [mut]` to the displayed value and type when a submission
  directly declares, assigns, or evaluates a mutable binding. The marker is
  REPL metadata about the binding rather than part of its value or type, and
  it does not propagate through a derived expression.

### 3.6 Constants

- An identifier beginning with an uppercase letter is a constant; no `const`
  or `let` keyword is added.
- Constants use declaration syntax such as `MAX_ITEMS := 100`.
- Constants may be declared only at top level or directly inside a `module` or
  `class`, never inside a method or control-flow block.
- Constant initializers are ordinary runtime expressions; a constant is not
  restricted to a target language's compile-time constant subset.
- Startup evaluates module and class constants according to the source-module
  initialization plan in §3.8, independently of target-language file or package
  ordering.
- Constants are always immutable and cannot be declared with `mut`, rebound,
  or passed to destructive APIs. For example,
  `DEFAULT_TAGS.push("work")` is a compile-time error.
- `Owner::NAME` selects a constant by its declaration owner, including nested
  modules and imported aliases. It retains the constant's checked type and
  immutability. Same-named constants in different owners remain distinct, and
  unqualified reads inside a method retain their lexical declaration owner.

### 3.7 Imports and Formatting

- Imports are explicit in every mode and are resolved before type checking.
- A named import selects public top-level declarations by their exact authored
  names. Modules, classes, records, enums, interfaces, type aliases, newtypes,
  constants, and functions may be imported this way. Each declaration may use
  `as` to choose a different local binding. The alias does not change the
  exported declaration identity, owner, runtime name, or provider selection.
  One authored source scope cannot bind the same declaration identity under
  multiple local names.
- A bare import selects exactly one public declaration root. Eligible roots are
  modules, classes, records, enums, interfaces, type aliases, newtypes, and
  constants; top-level functions require a named import. Resolution removes
  ASCII `_` from the logical final path segment and folds ASCII letter case,
  then compares that key with each eligible declaration name after folding
  ASCII letter case without removing declaration characters. It binds the
  unique match under its exact authored name. Zero matches and multiple
  matches are errors. A bare import may use `as` after root selection.
- Bare imports are neither lowercase package namespaces nor wildcard imports.
  Adding an unrelated export does not add a source binding. Named imports never
  search inside a declaration; members remain qualified by their owner.
- A class, record, module, enum, or newtype declaration owner is not an
  ordinary runtime value. It may be used in type syntax, to select members or a
  constructor, or as an explicit declaration reference in compiler-provider
  metadata. A bare owner in any other value expression is an error. Import
  aliases preserve this distinction because they preserve declaration identity.
- The declaration root is not required to be a module. A standard-library
  package whose central concept is a value or resource exposes the actual type
  as its root, so the same declaration is used for type annotations, class
  members, and instance members when the value's lifecycle permits authored
  annotations. It does not reserve that type name for a static-only utility
  namespace. In particular, `trb/std/file` exposes the opaque resource class
  `File`; source cannot construct it with `File.new()`.
- Trusted `File.open`, `Dir.open`, and `Dir#open_file` blocks acquire exact
  standard `File` or `Dir` resources and own their close. A required immutable
  `File` or `Dir` parameter of an authored method
  borrows an existing resource for that call; it does not acquire or close it.
  Immutable local aliases preserve that origin. Borrow annotations use the
  ordinary parameter/local syntax, without a public lifetime annotation.
  Returning or storing resources, nullable/container/function/transparent-alias
  resource types, `Any` erasure, and escaping callback capture are forbidden.
  Nested acquisition blocks and synchronous inline collection blocks can use
  outer resources; `concurrent_map` and first-class closures cannot capture them.
  External declaration providers cannot mint resource values or certify borrows.
  These rules use declaration identity, not the spelling `File` or `Dir`.
- While a resource is held, reached operations must be verified synchronous
  TypeRB source or explicitly admitted compiler-owned intrinsics. The shared
  typed-IR pass checks imported/generated helper bodies, constructors, defaults,
  and recursive calls before backend generation, including editor analysis.
  Unknown calls, native runtime edges, suspension, and unclassified operations
  fail closed. Borrow methods are checked even when unused. This is a lifetime
  rule, not a deterministic/pure profile or a termination guarantee. Synchronous
  filesystem I/O, ordinary control flow and non-resource mutation remain valid.
- Public operations have one canonical owner. An operation on an existing
  value is an instance method on that value. An operation naturally associated
  with an actual nominal type but not an existing instance is a class member on
  that type; this includes factories such as `File.open` and associated
  operations such as `Dir.children` and `Dir.create_all`. An algorithm with no natural value or
  nominal-type owner is a module member. A type-associated operation does not
  justify inventing a utility class when no actual nominal type exists. A
  second public spelling is permitted only when it expresses a documented
  semantic, lifecycle, or performance distinction. Compiler-owned intrinsic
  modules may remain as implementation details, but they do not create an
  additional public source spelling. An explicitly listed portable prelude
  binding is the narrow language-level exception: for example, `puts` may also
  be reached as `IO.puts`. This exception does not authorize packages to add
  static mirrors for receiver methods.
- Supporting declarations for an opaque standard type are initially peer
  top-level declarations, imported by exact name. Class-owned nested
  declarations and declaration merging are not implied by declaration-root
  imports. `FileMode`, for example, is a peer of `File` rather than a member of
  a separate `File` module or a nested `File::Mode` declaration.
- `activate PATH` enables a compiler or provider capability declared by the
  resolved target without creating a source binding. It accepts neither a
  named list nor an alias and rejects ordinary modules with no capability.
  An authored declaration import also enables the target's applicable
  capabilities. Activation is source-module-local and is not re-exported.
- The model argument of `trb/orm`'s `belongs_to`, `has_many`, and `has_one`
  follows ordinary declaration lookup. Import a target declared in another
  file. Models can import one another across directories in the same
  compilation unit. Model class names must be unique across the application,
  including when imported under distinct aliases. Association names and
  foreign keys derive from the declared models. Use `name:` and `foreign_key:`
  to override these defaults.
- Every imported declaration must be used. A bare root is used through its
  bound declaration, and every declaration in a named list is checked
  independently. If only a capability is needed, `activate` is the canonical
  bindingless form. Importing and activating the same canonical target in one
  source module is redundant.
- Project module identities come from paths below `sourceDir`; source files do
  not declare target packages.
- A direct module `name.trb` and directory entry `name/index.trb` define the
  same authored import root and cannot coexist in one resolved source graph.
  When only the directory entry exists, both `name` and `name/index` resolve to
  the same module identity and the shorter form is canonical. Project-aware
  formatting removes a terminal `/index` only after resolution proves that
  identity. Unresolved imports and source-only formatting without a project
  snapshot preserve the authored path.
- Formatting combines compatible named imports of the same canonical target
  and import group. For a compiler-proven root-stable target, it may convert
  between a singleton exact named import and the equivalent bare root, or
  expand a bare root when combining it with other named declarations. It does
  not perform those rewrites for a non-root-stable target, and never converts
  between `import` and `activate`.
- External TypeRB packages declare a canonical identity in
  `trbpackage.jsonc`. A project lock may map an explicit short import to that
  identity. Alias mappings are scoped to the application or declaring package,
  so two dependencies may use the same short name for different packages.
  Package source passes through the ordinary parser, checker, typed IR, and
  selected backend.
  Project configuration, manifests and locks follow the
  [package metadata contract](guides/package-metadata.md): exact schema keys,
  duplicate-key and invalid-Unicode rejection, explicit semantic checksum models,
  RFC 8785 canonical bytes and deterministic lock writing. Both `trbconfig.jsonc`
  and `trbpackage.jsonc` allow comments between tokens and reject trailing
  commas. The lock file `trb.lock` requires strict JSON.
- A REPL may add hidden imports for public declarations whose names resolve to
  exactly one project module, and for public types exported by portable
  standard packages. Ambiguous declarations still require an explicit import.
  Completion may present portable standard functions and declaration roots,
  including every matching origin; accepting one applies its ordinary named or
  bare import visibly to the input buffer. When the current submission is
  only the unresolved candidate, even a unique match remains a cancellable
  selection. Escape, Backspace, or Delete restores the original input without
  confirming the candidate. Confirming the selection replaces the editable
  input with only the import; a later accept submits that import. A selected
  declaration root may instead be confirmed with `.`, and a selected
  parameterized function with `(`. These commit characters prepend the visible
  import, preserve the candidate as an expression, insert the character after
  it, and keep editing active. Other ordinary characters cancel the selection
  and edit the original input. Completion inside a larger expression preserves
  that expression and prepends the import.
  The submitted source and history therefore remain valid ordinary TypeRB
  source. Hidden imports are an interactive convenience only; project source
  keeps the same explicit-import rule.
- Portable packages use `trb/std/*`. Mode-specific APIs use mode-checked
  `trb/platform/<mode>/*` packages.
- In TypeScript mode, a named import whose path belongs to a configured native
  dependency resolves through the declaration index produced by `trb install`.
  Its generated import keeps the original package specifier. Declaration
  shapes that cannot be represented safely are errors and never fall back to
  `Any`. A declarative adapter from an installed TypeRB package may replace
  indexed exports and records without changing the application import. An
  adapter may describe generic functions, classes with distinct instance and
  class members, non-constructible interfaces with readonly properties and
  instance methods, records, and transparent type aliases. Calls continue to
  use TypeRB's explicit type arguments, and
  generated TypeScript imports any transitive target types required by the
  selected contracts without exposing those helper names to TypeRB source. An
  adapter may mark a Result-returning function field or parameter with the
  `result_to_promise_rejection` bridge. The TypeScript backend then unwraps the
  callback's `Result`, resolves `Ok(value)`, and rejects the exact `Err(error)`
  payload only at that native boundary. A native function or instance member
  may instead use the call-level `promise_rejection_to_result` bridge and
  declare `Result<T, String>`. The call becomes a TypeScript suspension root;
  resolution produces `Ok`, and a synchronous throw or Promise rejection
  produces `Err` from `Error.message` or `String(value)`. `Promise<void>` maps
  to `Result<Unit, String>`. If String conversion throws, the error is
  `"Unknown native rejection"`. Other error projections are not yet accepted.
- Automatically indexed native TypeScript functions preserve their top-level
  `null` and `undefined` representations at direct call boundaries. Both map to
  TypeRB `nil`; a returned `undefined` becomes the TypeScript backend's `null`.
  A `nil` argument becomes `undefined` only when that native parameter accepts
  `undefined` but not `null`. Parameters accepting both receive `null` for an
  explicit `nil`. An omitted optional argument stays omitted, so omission and
  explicit `nil` may have different native behavior. Conversion evaluates each
  argument once, preserves evaluation order and non-null values, and does not
  copy arrays or other values. A native function requiring conversion must be
  called directly; wrap its call in a typed `fn` to pass it as a value. Array
  elements and callback signatures requiring nested `undefined` conversion are
  not supported by automatic indexing and produce diagnostics. This rule does
  not add native object member or JSX property conversion.
- A package-owned declaration adapter uses a versioned, mode-independent
  semantic catalog selected for one native ecosystem by
  `declarationAdapters.<mode>` in the package manifest. The common host
  strictly decodes the catalog and validates its protocol shape and checksum.
  The selected ecosystem adapter validates native-dependency ownership, name
  conflicts, and adapter-specific bridge kinds before import. Direct import
  from an installed native declaration system is currently available only for
  TypeScript. A declaration adapter cannot execute compiler code, access
  compiler AST or typed IR, or emit target source.
- A Ruby TypeRB package may select a fixed Declaration Protocol version 3
  catalog with `declarationProviders.ruby`. The package must declare at least
  one Ruby native dependency and provide a root `index.trb`; importing that
  root activates the catalog and retains the root module's ordinary runtime
  loading. The catalog provider identity must equal the package's canonical
  name. It may declare fixed external types, modules, properties, methods,
  generics, overloads, and literal-dependent signatures. It cannot execute
  compiler code, emit source, claim project source declarations, supply
  project rules or runtime types, select runtime operations or call
  specializers, declare compiler-controlled block behavior, or weaken nominal
  representation boundaries. Strict decoding rejects unknown fields, trailing
  data, empty catalogs, symlinked catalogs, unsafe `Any` or invalid signature
  types, and compiler-derived representation metadata. A declaration name that
  conflicts with another active provider or a project declaration is an error.
  Class-body declaration rules are available only to the bundled
  project-aware subset and are rejected in fixed catalogs.
  Other modes and project-aware external providers are not supported by this
  capability.
- A package may pair `declarationAdapters.<mode>` with
  `runtimeAdapters.<mode>` in Go, Ruby, or TypeScript mode. Native Runtime
  Adapter Protocol version 1 maps a canonical `module#export` identity to a
  declared native dependency, target module, and top-level function symbol.
  Every export in a runtime-backed declaration module must have the exact
  non-generic `(String) -> String` signature; direct and runtime-backed exports
  cannot share a module. The runtime binding may declare that the call suspends
  and that the generated backend passes its hidden execution scope before the
  string argument. Runtime adapter data is strictly decoded and validated but
  never executed by package resolution or checking. Target shims and ordinary
  TypeRB package source own JSON envelopes, SDK error normalization, and
  conversion to domain `Result` values.
- A package may declare one explicit declaration-adapter conformance project
  per mode with `adapterTests.<mode>`. Its config path stays below the package
  root and its native check is a structured argument vector rather than a
  shell string. Only `trb adapter test` executes that command, after validating
  the adapter, verifying that the project installs the current package, and
  building the project. Package resolution, installation, compilation, and
  import never execute adapter tests, and the test command does not install
  dependencies implicitly.
- Official formatter command: `trb fmt`.
- Formatting must preserve program meaning. Before removing whitespace between
  ordinary TypeRB tokens, the formatter verifies that re-lexing does not fuse
  them into a different token or operator. It retains a separating space when
  the boundary would change.
- `NativeStatement`, `NativeExpression`, and `NativeBlock` are opaque
  formatting islands. Their internal bytes, including whitespace, newlines,
  and comments, are preserved. Only their shared leading indentation is moved
  to match the surrounding TypeRB block. Ordinary TypeRB outside an island is
  still formatted canonically.
- Canonical TypeRB indentation is one tab per nesting level. Formatter
  configuration is not part of the current language; a future configuration
  surface may select a different indentation style without changing language
  semantics.
- Interactive multiline REPL input displays each indentation level as two
  spaces while it is open and after the accepted input remains on screen.
  Enter reindents the open submission and inserts the indentation for the next
  line; accepting a complete submission converts the value passed to the
  compiler and stored in history to canonical tab indentation without changing
  the displayed width.
- REPL diagnostics identify the accumulated interactive source as `(trb)` and
  retain one-based line and column positions. Locations inside the active
  project use paths relative to the project root, while locations outside it
  retain absolute paths. Runtime evaluation failures use the innermost typed-IR
  source location when one is available; REPL operation errors without a source
  location retain the `trb: repl:` prefix.

#### Unused bindings

- A local binding declared inside a method must be referenced. Iterator block
  parameters and payload-pattern bindings follow the same rule.
- The exact name `_` explicitly discards an iterator or pattern value and
  cannot be read as an expression or used as a local declaration name. A name
  that begins with `_`, such as `_value`, remains a normal readable binding but
  is exempt from the unused-binding error. This opt-out applies consistently to
  method-local, iterator, and payload-pattern bindings. More than one binding
  with the same name, including `_`, remains a duplicate in one block or
  pattern.
- Leading `_` therefore remains context-sensitive but unambiguous: it marks a
  class member private in a member declaration and opts a lexical binding out
  of required-use checking in a local, iterator, or pattern declaration. A
  lexical binding keeps ordinary scope precedence over a same-named member.
- Method parameters, fields, constants, and top-level bindings are not subject
  to the local unused-binding rule. The REPL also permits an import-only
  submission because a later submission may use it; project builds still
  enforce ordinary import usage.

#### Typed filesystem boundary

- Ambient `File.open`, `Dir.open`, `Dir.children`, and `Dir.create_all` require the exact
  standard `Path` value. Neither String nor `RelativePath` converts implicitly.
- `File.open` exposes only an acquired regular-file handle. It checks handle
  metadata before the body and, for `Write`, before truncation. Non-regular
  handles fail with `open` / `Other`; failed acquisition does not run the body,
  and any acquired handle is closed. FIFO acquisition must not wait for a peer
  before validation. Host implementations unable to provide this contract
  reject acquisition before opening, rather than using a pathname precheck.
  This is not a general filesystem time bound or path-containment guarantee.
- `DirEntry<P>` retains its path domain; ambient listing returns
  `DirEntry<Path>` and anchored listing returns `DirEntry<RelativePath>`.
  Listing requires named `max_entries`, checks that bound
  during enumeration, and returns `InvalidLimit` or `TooLarge` for invalid
  bounds or overflow. It never returns a silently truncated listing.
- `FileSystemError.target` is the sum `FileSystemTarget::Host(Path)`,
  `Relative(RelativePath)`, or `Root`. Ambient operations produce Host targets.
  Anchored operations, including operations on a borrowed File acquired from
  a Dir, preserve their Relative or Root domain and do not expose native error
  text containing the absolute anchor path.
- `File#read_text` uses strict UTF-8, preserving a leading BOM and returning
  `InvalidEncoding` for invalid bytes after enforcing `max_bytes`. Explicit
  Bytes conversion retains its separate replacement policy.
- `Dir.create_all` returns `Result<Unit, FileSystemError>`, follows ordinary
  host path resolution, preserves existing directory permissions, and does not
  roll back completed ancestor creation on failure. It is not a containment API.
- `Dir.open(Path)` acquires an opened directory anchor. `Dir#children`,
  `Dir#create_all`, and `Dir#open_file` resolve validated RelativePath values
  without escaping that anchor, including under concurrent pathname replacement.
  Root listing uses omitted/nil path, not an empty RelativePath. Child entry
  paths remain relative to the original anchor. Internal relative symlinks may
  be followed; absolute, escaping, or unresolvable symlinks are rejected.
  Listing classifies symlinks as Other and rejects any name outside the
  RelativePath component grammar with UnsupportedName.
- `Dir#try_lock(RelativePath)` takes a parameterless structured block and
  returns `Result<T, FileSystemError>`, where its final body value is T. It
  acquires a nonblocking exclusive lock on a dedicated regular file, creating
  that file if absent without truncating existing content. Leaf symlinks and
  nonregular handles are rejected. Contention, including same-process reentry,
  returns `Busy` without entering the body. There is no public lock handle.
  The lock scope uses the same synchronous source and cleanup/error-priority
  rules as File acquisition. Scope exit or process termination releases the
  lock; the file is never removed or replaced by the operation.
  This coordinates writers using the same stable file and protocol, not
  independent clones, uncooperative writers, or distributed leases. The native
  Linux/macOS adapter uses the host's advisory flock operation. Unsupported
  host operations return Unsupported; filesystem names are not an allowlist.
  Cross-machine/network locking semantics are not guaranteed by TypeRB.
  Nonblocking describes lock contention, not a bound on filesystem I/O time.
- Anchored operations currently require the Go native Linux/macOS adapter
  (also used by the Go-mode typed-IR REPL). Other backends reject these operations
  at build time. Runtime hosts unable to supply the guarantee reject acquisition;
  no pathname-prefix or realpath-check fallback is permitted. This guarantee
  concerns pathname resolution, not mounts, hardlink provenance, special
  filesystems, other ambient authority, or a general sandbox.

### 3.8 Program Entry

- A function or method with no parameters must include the empty parameter
  list `()`, including when it declares a result type.
- A runnable project defines exactly one top-level `def main()`. The runnable
  declaration takes no parameters or type parameters and has no return
  annotation. A class, enum, interface, or module member named `main` is an
  ordinary non-entrypoint method and follows the usual method rules.
- A standalone file-root program also starts from one top-level `def main()`
  in its selected entry file. The entry and the transitive closure of its
  explicit project imports form the program; unrelated sibling files are not
  discovered implicitly.
- Project and standalone entrypoints have the same signature and
  startup rules. Selecting a file never turns top-level statements into a
  second script execution model or makes a function named `main` ordinary.
- The application and each manifest-owned TypeRB package are compilation units.
  Dependencies between units remain acyclic. Source modules within one unit may
  import each other, including self imports. Declarations and signatures are
  collected across the unit before function bodies are checked.
  Directories do not add another acyclicity requirement. Moving a source module
  and updating its imports preserves validity, declaration identity, visibility
  and meaning, except for the explicitly layout-dependent features below.
- Startup checks the project's production sources but initializes only runtime
  roots and their transitive source imports. A configured application starts
  with its entry module; a standalone invocation starts with its selected file.
  A library module is activated when reached through those imports. Unreferenced
  production modules are checked without executing their initializers.
- For each ordered root, visit imports in authored declaration order, initialize
  dependencies first, then initialize the module's values in declaration order.
  Shared modules initialize exactly once. Only after initialization does startup
  invoke `main`. Class/module constants use their position in this declaration
  order; class field defaults still execute on construction. This rule applies
  unchanged to acyclic source imports and does not introduce forward value
  references within a source module.
- A cyclic strongly connected component initializes as one group after its
  dependencies. Module discovery follows the ordered roots and authored import
  order. Inside the group, initializers of top-level values and module/class
  constants are ordered by their checked value dependencies and by declaration
  order within each module. Remaining ties use module discovery order and then
  declaration position. Shared values initialize exactly once.
- Initializer dependencies include reads in transitively called source methods,
  constructors and evaluated defaults. Creating a function value does not
  execute its body. An initialization dependency cycle is a TypeRB error with
  source locations; a cycle that prevents constant type inference is diagnosed
  separately and may require a type annotation.
- Classes in a cyclic group are prepared before its values, with superclasses
  before subclasses. Instance defaults still run at construction time. An
  unverified native superclass hook cannot be moved into preparation.
- Calls reached from a cyclic group's initializers must have checked source
  targets or compiler-known implementations that cannot reenter TypeRB through
  an opaque edge. Unresolved indirect calls and unverified native calls are
  errors in those initializers, including when reached through source helpers.
  A missing callback argument does not establish this property; external
  declarations do not grant it. These extra restrictions do not apply to
  acyclic modules or to ordinary function execution after initialization.
  Native-library loading side effects remain outside this initialization-order
  guarantee.
- Inheritance cycles, non-terminating type aliases and infinitely sized value
  layouts remain errors; allowing cyclic imports does not relax those rules.
- Package integrations may contribute explicitly discovered roots. The entry's
  import closure comes first, followed by discovered modules in canonical module
  path order. Compiler-injected imports for entry-owned provider glue belong to
  discovery, rather than changing authored import order. Existing provider
  activation rules still apply. Discovered roots may import the entry's declarations without invoking
  its `main`.
- Layout-dependent exceptions are `sourceDir` membership and file selection,
  file-based web routes and middleware, ORM model registration, job discovery,
  and canonical-path ordering of selected tests and discovered integration roots.
  These explicit features retain their existing configuration and grouping rules.
- Generated target paths and identifiers are compiler-owned implementation
  details, not a public Go library API. Go emission initially groups a compilation
  unit into one package with a separate small program entry. This grouping does
  not determine source-module initialization order. Native Go package imports
  from TypeRB continue to use their declared adapter contracts.
- `main` is a language convention and is not configurable in
  `trbconfig.jsonc`.
- Projects intended only as libraries may omit `main`.

Build and execution behavior belongs to the [CLI reference](cli.md).

### 3.9 Boolean Conditions

- Conditions in `if`, `elsif`, `while`, a conditional expression, and a
  conditional control-transfer statement must have the non-nullable `Boolean`
  type.
- TypeRB does not apply Ruby, JavaScript, or target-specific truthiness to
  portable conditions. Values such as `0`, `""`, `nil`, collections,
  `Boolean?`, and `Any` are rejected as conditions.
- An explicit Ruby-native project may use an `Any` condition as a compatibility
  escape hatch while compiler-owned library providers are still incomplete.

### 3.10 Operators

- `!` accepts non-nullable `Boolean`; unary `+` and `-` accept a
  non-nullable `Integer` or `Float` and preserve that type.
- `+` accepts numeric values or two `String` values. `-`, `*`, `/`, and `**`
  accept numeric values. When one numeric operand is `Float`, an `Integer`
  operand is widened and the result is `Float`; two `Integer` operands retain
  an `Integer` result. `%` accepts two `Integer` values.
- `<`, `<=`, `>`, and `>=` compare numeric values with the same widening rule.
  Portable `==` and `!=` compare numeric values, matching non-nullable
  `Boolean` or `String` values, two values of the same payloadless enum type,
  two `nil` values, or a nullable value with `nil`. `nil == nil` is `true` and
  `nil != nil` is `false`. Comparing with `nil` is the canonical absence test;
  TypeRB does not define a separate `nil?()` method. Equality for
  payload-bearing enums is reserved until one structural rule can be
  implemented identically by every backend.
- A binary operator at the end of a line continues the expression until
  the next operand, even outside parentheses. Trailing comments, comment
  lines and blank lines do not end the continuation. An operator at the
  beginning of a new line does not continue the preceding statement.
- `&&` and `||` accept two non-nullable `Boolean` values and
  return `Boolean`. Compound assignments apply the corresponding binary rule
  before checking that the result remains assignable to the mutable target.
- Integer `/` truncates toward zero, `%` is its corresponding remainder, and a
  negative exponent is invalid for Integer `**`. Backends and the REPL preserve
  these semantics instead of inheriting different target-language behavior.
- Integer `+`, `-`, `*`, `/`, `%`, `**`, unary `-`, and their supported
  compound assignments are checked against the portable Integer range. An
  out-of-range result is a runtime failure rather than wraparound, rounding, or
  a recoverable `Result`.
- Float arithmetic follows binary64 edge behavior in every backend and the
  REPL. Unary negation reverses the sign of zero, including literal operands
  and nested negation. Division by positive or negative zero produces the
  corresponding infinity, `0.0 / 0.0` produces NaN, overflow produces infinity, and a
  negative base raised to a non-integral Float exponent produces NaN rather
  than a target-specific complex value.
- A Float multiplication followed by addition or subtraction may be contracted
  into a fused multiply-add operation with one binary64 rounding. This applies
  to `a * b + c`, `c + a * b`, `a * b - c`, and `c - a * b`, including equivalent
  uses through temporary bindings. Contraction is permitted, not required;
  assignments and parentheses do not require intermediate rounding. An
  independently observed product still has its ordinary binary64 value.
  Fused and separately rounded execution can differ in low bits, zero tests,
  and whether the intermediate product overflows. Float results therefore
  need not be bit-identical across backends, targets, or optimization choices.
  This permission does not allow arbitrary reassociation, changing operand
  evaluation order or count, dropping observable effects, or assuming that
  NaN, infinity, or signed zero cannot occur. All other arithmetic rules,
  including checked Integer operations, remain unchanged.
- Parenthesized TypeRB expressions retain their AST precedence in generated
  code. Ruby-specific matching, comparison, and bitwise operators (`=~`, `!~`,
  `<=>`, `~`, `|`, `&`, `^`, `<<`, and `>>`) require an explicit Ruby-native
  import until portable semantics are defined.

#### Conditional expression

- `condition ? then_expression : else_expression` is the conditional
  expression. It is the only ternary operator and has lower precedence than
  every binary operator.
- The condition is evaluated once. Exactly one branch is then evaluated, so
  side effects and failing operations in the unselected branch do not run.
- An expected result type (for example a return, an annotated binding, or
  a parameter) applies to the final value of each branch of a conditional,
  `if`, or `case`. This gives `nil` a nullable context and `[]` its element
  type. An explicit `Any` accepts branches of different types, as in
  `item: Any := ready ? 1 : "pending"`. With an expected `Any`, a conditional
  operator, `if` or `case` expression preserves the selected branch's type.
  This includes elements in an `Array<Any>` literal and values in a
  `Hash<String, Any>` literal. For example, when `ready` is true,
  `item: Any := ready ? 1 : 0.5` holds the Integer `1`. With an expected
  `Float` or an inferred type, the same expression gives the Float `1.0`.
  Without an expected type, incompatible branches remain an error.
- Its branch types use the same safe common-type rule as a value-producing
  `if`. The compiler does not choose `Any` or synthesize a union merely to
  combine incompatible alternatives.
- An unparenthesized conditional expression cannot contain another conditional
  expression. Parentheses make the intended grouping explicit; the official
  linter may still discourage nesting when a complete `if` is clearer.
- The canonical formatter writes one space on each side of `?` and `:`. A
  callable suffix remains part of its identifier, so
  `ready?() ? "ready" : "waiting"` is unambiguous.

### 3.11 Loop Control

- `break` exits the innermost enclosing `while`, `each`, `each_slice`, or
  `each.with_index` loop.
- `next` skips the remainder of the current iteration of that innermost loop.
- Both are statements with no value form. They are compile errors outside a
  loop and have identical semantics in every mode.
- `return` remains distinct: it exits the enclosing method, including when it
  appears inside an iteration block.
- A simple transfer may add a trailing `if` condition:
  `return value if condition`, `return if condition`, `break if condition`, or
  `next if condition`. The formal construct is a conditional control-transfer
  statement, shortened to conditional transfer. Its value, when present, is
  evaluated only when the condition is true.
- Trailing `if` is not a general statement modifier. Calls, assignments, and
  other statements such as `notify() if condition` are syntax errors.
  `unless` is not part of the portable grammar.
- Because `return if condition` is the bare conditional-return form, a complete
  value-producing `if` should be assigned and returned separately or replaced
  by a conditional expression.

Compiler-owned package declarations may mark a block operation as structured.
Unlike a target-language callback, a structured block remains in typed IR and
may produce the declared call result without changing lexical control flow. A
whole structured block call can be used as an initializer, assignment value,
or return value:

```trb
result := records.process_each() do |record|
	puts(record)
end
```

The result must be assigned or returned; silently discarding it is an error.
An ordinary structured iteration retains the same `return`, `break`, and
`next` owners as a portable iteration. A Result-boundary structured block is a
cleanup boundary: authored `return` cannot cross it, and `break` or `next`
cannot cross it to an outer loop. A loop or function value nested inside the
block still owns its local transfers. A Result-boundary structured iteration
also rejects authored `return`, while `break` and `next` retain their local
iteration meaning. Prefix `try` may return an Err to the structured boundary;
the operation completes its rollback or cleanup before an outer `catch`
handler runs. Ordinary call blocks are not value-producing unless their
package declaration explicitly provides structured lowering.

Portable Array transformations `map`, `select`, and `reduce` use the same
typed-IR boundary. Their block expressions can appear directly in call
arguments, collection literals and operator operands, and support postfix
chaining. Both brace and `do/end` blocks retain ordinary statement bodies in
these positions. For example, `puts([1, 2].map { |value| value * 2 }[1])`
prints `4`.

Sequential Range transformations traverse retained bounds directly. They do not
first expand the Range into an Array. Short-circuit operations stop before
visiting later elements; `map` and `select` allocate only their output sequence.

`reduce` evaluates its source once, then its initial argument
once, before traversal begins. Changes to the retained source made by the
initial argument are visible to traversal. An empty source still evaluates the
initial argument and returns its value without invoking the block. Failure in
the source prevents the initial argument from running; failure in the initial
argument prevents traversal.

Sequential Array transformations retain their source reference once and use
the same live traversal as `each`: before each invocation, read the current
length and the element at the next nonnegative index. This applies to `map`,
`select`, `reduce`, the predicates and searches below, and key collection for
`sort_by` and `sort_by_descending`. Appended elements are visited, replacement
of unvisited elements is visible, and shortening can end traversal. Insertion
or removal before the next index can cause a value to be revisited or skipped.
Rebinding the source variable does not replace the retained Array. Suspending
and synchronous blocks follow the same rule.

Each invocation retains the visited element before running the block.
`select` and `find` return that value when their predicate matches, and keyed
sorting pairs that value with the block's resulting key. Reassigning the block
parameter or replacing the source entry does not replace the retained value;
mutation of a referenced object remains shared. `with_index` binds the current
position separately from the traversal cursor, so reassigning its block
parameter does not affect traversal. Key collection completes before sorting,
and equal keys retain visitation order.

Readonly bindings restrict mutation through that reference; they do not freeze
the Array, copy it, or hide changes made through a mutable alias. These rules
therefore apply equally to traversal through a readonly alias. To isolate the
outer sequence from mutations to the original Array, traverse an explicit
`dup`; its referenced elements remain shallowly shared. `concurrent_map` has
its separate concurrency and ownership contract below.

The short-circuit predicates `any?`, `all?`, and `none?`
and searches `find` and `find_index` require one non-nullable Boolean result
expression at the end of their block. Transformation blocks may contain
ordinary statements before that final expression; their locals are scoped to
one element evaluation. They evaluate from left to right and stop when the
result is known.
Empty Arrays produce `false`, `true`, and `true` for the predicates;
`find` and `find_index` return a nullable element and nullable `Integer`, with
`nil` for no match. `return`, `break`, and `next` are not accepted inside a
value-producing transformation block; use `each` when control must leave or
skip the enclosing iteration. Indexed predicate blocks are not currently
enabled.

Brace iteration and call blocks use the same statement grammar as `do/end`
blocks. Newlines and semicolons separate statements; nested `if`, `case`,
`while` and iteration retain their ordinary lexical scope and control-transfer
owners. Changing the delimiter does not relax a block's type, effect or
control-transfer restrictions. Comments and diagnostics retain their original
source positions.

`Array#concurrent_map` is the import-free bounded concurrent transformation:

```trb
pages := urls.concurrent_map do |url|
	fetch_page(url)
end

pages := urls.concurrent_map(limit: 4) do |url|
	fetch_page(url)
end
```

Its block maps `T` to `U` and the result is `Array<U>` in input order. A
`Result` block value is an ordinary `U`, so the operation returns an
`Array<Result<U, E>>`; there is no implicit aggregation or propagation. Empty
input returns an empty Array. Element start and completion order are
unspecified, and CPU parallelism is not guaranteed.

The optional named `limit` is a positive `Integer` bounding active element
blocks. Its portable default is 8. A non-positive literal is a compile-time
error and a non-positive dynamic value is a runtime contract failure. Lowering
uses a bounded worker set rather than one eagerly created task per element.

An outermost call owns a structured task group whose capacity is its explicit
limit or the default 8. A nested `concurrent_map` joins the current group and
cannot expand that capacity; its own explicit limit may reduce its local
admission. A parent element temporarily returns its permit while joining a
nested map, then reacquires it before continuing. A completed outermost call
does not leave its group attached to later independent calls.

The call returns only after all admitted child work has been collected. Parent
cancellation stops admission, propagates cooperatively through the hidden
execution scope to active work, and collects that work before leaving the
call. The operation is available only inside a function or method, except at
the interactive REPL top level.

The block follows the other value-producing transformation rules and rejects
`return`, `break`, `next`, and prefix `try`. Assignment to an outer binding is
also rejected. Captured lexical values are initially limited to
concurrency-safe scalars, Bytes, Ranges, and recursively safe records, enums,
newtypes, nullable values, and unions. Arrays, Hashes, StringBuilder, function
values, `Any`, classes, and interfaces are not concurrency-safe captures.
Each element binding is local to one block evaluation, but an element value is
not uniquely owned: an Array may contain the same reference more than once.
Mutable reference elements and mutable-reference parameters of transitively
reached authored calls are therefore borrowed: reading is allowed, but mutation
through Array, Hash, StringBuilder, or other borrowed reference storage is
rejected. Direct aliases and containers derived from borrowed references remain
borrowed. Borrowed state is monotonic for a binding, so rebinding it to a fresh
value does not restore unique ownership; use a new local binding for
independently created storage. Values created inside one element evaluation are
task-owned and may be mutated directly. Calls to
same-module authored top-level functions, module or class methods, instance
methods, and constructors are followed transitively and checked for shared
lexical mutation.
Constructor auditing includes parameter defaults and class field defaults,
including classes with no explicit `initialize`. Direct field initialization on
a fresh constructor receiver is allowed. Other instance field mutation is
rejected without an ownership contract because the checker cannot prove that
the receiver is unaliased. Calls through interface-typed receivers or function
values require an explicit concurrency-safety contract; no authored contract
syntax exists yet, so those calls are rejected. Native calls from the block must
propagate the compiler-owned execution scope. Explicit safety contracts for
captured package-owned handles remain deferred.

Array sorting is stable and non-destructive. `sort()` and
`sort_descending()` use the element's portable natural order. `sort_by` and
`sort_by_descending` use their block's final expression as a key evaluated
exactly once per element; no statement in the block may use an operation that
may fail. Equal
elements or keys retain their input order in both directions. Portable natural
order currently covers non-nullable `Integer`, `Float`, and `String`: numeric
values use numeric order, Strings use Unicode code point order without locale
collation, and Float `NaN` values follow all ordinary numbers in both
directions. Negative and positive zero compare as equal. Arbitrary comparators
and mixed-direction multi-key ordering are not part of the current language.

`uniq()` returns a new Array containing the first occurrence of each value in
input order. It uses portable `==` and is therefore available only when that
equality is defined for the element type. `concat(other)` returns a new Array
with the receiver's elements followed by `other`; neither input is mutated.
Unlike Ruby's destructive `Array#concat`, TypeRB `concat()` follows the
language's non-destructive collection default and does not require `mut`.
`index(value)` uses the same equality contract and returns the first matching
position as `Integer?` without a block.

### 3.12 Hashes

- A portable hash type is written `Hash<K, V>` with exactly two type
  arguments. Bare `Hash` is rejected outside the explicit Ruby-native
  compatibility surface.
- Portable keys are currently non-nullable `String` or `Integer` values. A
  literal must use one homogeneous key type. The label-style `name: value` literal
  spelling has a `String` key in portable TypeRB; it becomes a Ruby `Symbol`
  only under an explicit Ruby-native import.
- Literal entries are evaluated in authored order, with each key evaluated
  before its value. Every entry is evaluated exactly once, including entries
  overwritten by a later equal key; the last value for that key is retained.
- Non-empty literals infer their key and value types. Equivalent values retain
  their type; values with a safe most-specific common type use that type and
  receive the required implicit conversions. For example, Integer and Float
  values infer Float. Values without a safe common type retain their
  alternatives in a normalized union such as `Integer | String`. An empty `{}`
  receives its type from a declared variable, field, parameter, record field,
  assignment target, or return type, or from the first constraining statement
  of a fresh unannotated mutable binding as defined in section 3.2.
- A fresh literal may be contextually widened when every entry is assignable,
  for example `Hash<String, Any> := {"count" => 1}`. Existing mutable Hash
  values are invariant in both arguments, preventing an alias from inserting
  a value that violates the original Hash type.
- Updating an entry requires a `mut` receiver. `hash[key] = value` may insert
  or replace an entry and checks both key and value types.
- `hash.each do |key, value| ... end` binds a `K` key and its `V` value through
  structured iteration IR. It requires exactly two block parameters and has
  the same `break`, `next`, and enclosing-method `return` behavior as Array
  iteration. Iteration uses a shallow entry snapshot captured before the first
  block call, while enumeration order is unspecified.
- `hash[key]` is a required lookup and raises a runtime error when the key is
  absent in every backend and the REPL.
- Compound assignment to a Hash entry is reserved until its evaluate-once and
  missing-key behavior is represented directly in typed IR. Write
  `hash[key] = hash[key] + value` in the current language.

Arrays and Hashes describe homogeneous collections. A union element type
retains the alternatives of heterogeneous collection values, while a future
Tuple retains the type of each array-like position and a `record` retains the
type of each named field. `Array<Integer | String>[0]` therefore remains
`Integer | String`; exact constant-index inference belongs to Tuple.

The complete public collection receiver API belongs to the
[standard-library reference](standard-library.md).

### 3.13 Records

- A record is a closed nominal product with immutable named fields.
- Its identity includes the declaring source module and namespace. Import
  aliases preserve that identity; records with matching names or field shapes
  in different namespaces are distinct types. Field annotations and defaults
  resolve names in the record's declaring scope.
- A `mut` record binding permits rebinding the complete value, not direct or
  compound assignment to its fields. Collection values held in fields retain
  the ordinary collection mutation rules; field immutability is not recursive
  immutability of their contents.
- Construction is keyword-only. Every required field is supplied exactly once;
  unknown and duplicate field labels are errors.
- A field may use `name: Type = expression`. Required fields must precede
  fields with defaults. A default is checked against its declared type and may
  reference only earlier fields.
- Explicit argument expressions are evaluated left to right in authored order.
  Omitted defaults are then evaluated once per construction, in declaration
  order and in the defining module. Explicit `nil` is not omission.
- Constructor defaults are not a wire-decoding policy. JSON, ORM, web, and
  other decoders apply only their explicitly declared missing-field behavior.
- The canonical annotated spelling is
  `name: Type = expression @attribute(...)`.

**JSON conversion order.** `JSON.parse`, `JSONC.parse` and `JSON.decode<T>`
validate the complete document's syntax first. For duplicate object names,
only the last value participates in conversion. Report the first conversion
error in depth-first order, visiting array elements by increasing index and
object members by ascending unsigned UTF-16 code units of the decoded name.
Apply JSON Pointer escaping after ordering. For example, `/a/0/10` precedes
`/a/0/2` and `/a/1`. This rule does not specify Hash iteration order.

**JSON number decoding.** Wherever the checked schema for `JSON.decode<T>`
expects a `Float`, a JSON number may exceed the portable `Integer` range
even if it has no fractional part. The decoder rounds an inexact value to
the nearest IEEE 754 binary64 value, breaking ties toward the even significand.
A nonfinite result is a decode error. This rule follows the expected type
through nullable values, array elements, hash values and record fields,
using the wire name after any `@json` renaming.

At all other positions, including unknown fields, an integral number outside
the portable range remains a decode error. The same range check applies to
`JSON.parse`, which has no expected type.

**JSON output.** `JSON.encode` and `JSON.stringify` use the string, number,
and property ordering rules of [RFC 8785, section 3.2](https://www.rfc-editor.org/rfc/rfc8785.html#section-3.2).
They emit compact JSON and recursively sort object members by the unsigned
UTF-16 code units of the unescaped wire name after `@json` renaming. They
preserve array order.

String keys and values escape quotation marks, backslashes and U+0000
through U+001F. Other characters, including `<`, `>`, `&`, U+2028 and U+2029,
remain literal. Integers retain their exact decimal value. Finite Floats
use the shortest round-tripping digits, fixed notation for nonzero
magnitudes in `[1e-6, 1e21)` and lowercase exponential notation outside it.
Both zeros become `0`. Nonfinite numbers produce an encoding error.

These output rules do not guarantee full JSON Canonicalization Scheme
conformance. Existing Unicode replacement and input handling still apply.
When embedding JSON in HTML, escape it for the specific HTML context.
For example, a JSON string can contain a literal `</script>`.

### 3.14 Enums, raw values, and sum types

An `enum` declaration defines a closed nominal set of uppercase variants. It
is allowed at top level or directly inside a module. TypeRB uses the shared
variant and exhaustive-case model for two related but distinct purposes.

#### 3.14.1 Enumerated values and raw values

- An ordinary member is a payloadless value such as `Ready`.
- A raw-value enum assigns every payloadless member an explicit String or
  Integer literal, such as `Pending = "PENDING"` or `Unknown = -1`. This adds
  an external representation to the ordinary enumeration model.
- Once one member has a raw value, every member must have one of exactly the
  same type. Raw expressions, duplicate raw values, payload fields, implicit
  numbering, and generic raw-value enums are rejected.
- A raw-value enum remains nominal. It does not implicitly become its raw
  String or Integer type. `value.raw_value()` performs the outward conversion;
  `EnumName.from_raw(raw)` returns
  `Result<EnumName, EnumValueError>`. These generated names are reserved only
  inside enum declarations.
- A qualified variant such as `OrderStatus::Completed` is an enum value and
  supports the same instance methods as a stored value. Nested module names
  and import aliases preserve the enum's declaration identity for both raw
  conversion directions.

```trb
enum OrderStatus
	Pending = "PENDING"
	Completed = "COMPLETED"

	def terminal?(): Boolean
		return self == OrderStatus::Completed
	end
end

status := OrderStatus::Completed
raw := status.raw_value()
parsed := OrderStatus.from_raw("PENDING")
```

Typed JSON codecs encode a raw-value enum as its raw String or Integer and
decode only declared raw values. Unknown input produces `JSON::Error`; the
target-language object representation never determines the wire value.

#### 3.14.2 Payload enums as sum types

- A payload enum has at least one payload-bearing variant such as
  `Value(value: String)`. It may also contain payloadless variants. Payload
  variants use one or more required typed fields in the
  `positional-only | * | named-only` regions. Defaults, rest fields, native
  keyword syntax, and untyped fields are rejected.
- A payload enum cannot also be a raw-value enum. The payload is variant data,
  not the external representation of an enumerated constant.
- A payload value is constructed with `EnumName::Member(value, ...)`, using
  labels for fields declared after `*`. Named-only arguments may be reordered
  after all positional arguments. Unknown or duplicate labels, missing fields,
  and using the wrong region are compile-time errors. Payloadless members are
  values and are not callable.
- A separate `sum` declaration is not introduced. Payload-bearing enum
  variants provide TypeRB's closed sum-type model.

```trb
enum Token
	Text(value: String)
	Renamed(id: Integer, *, before: String, after: String)
	EOF
end

def describe(token: Token): String
	case token
	when Token::Text(value)
		return value
	when Token::Renamed(id, after: current, before: previous)
		return id.to_s() + ": " + previous + " -> " + current
	when Token::EOF
		return "eof"
	end
end

renamed := Token::Renamed(7, after: "new", before: "old")
```

#### 3.14.3 Shared enum behavior

- Members are explicitly qualified with `EnumName::Member`. They infer the
  enum's nominal type and cannot be mixed with members of another enum even
  when the member names match.
- Enums may declare instance methods after all members. `self` has the enum's
  nominal type, and the same method surface applies to ordinary, raw-value,
  and payload enums. Enum class methods are not yet user-definable.
- Portable `case` dispatches on variants. A payload pattern such as
  `when Token::Text(value)` introduces immutable bindings whose types come from
  the variant declaration. Positional payload fields are bound in order;
  named-only payload fields use their labels and may be reordered after all
  positional bindings, such as
  `when Token::Renamed(id, after: current, before: previous)`. Current patterns
  bind every payload field; partial patterns, guards, nested patterns, and
  wildcard syntax are reserved. Unknown or duplicate field labels, duplicate
  branches, and duplicate bindings are errors.
- Without `else`, a case must list every member. With `else`, omitted members
  are handled by that branch. The selector is evaluated exactly once in every
  backend and the REPL.
- An enum member may carry postfix attributes after its name, payload, or raw
  value. The core language preserves and type-checks attribute arguments but
  assigns no behavior to an attribute name; a compiler-integrated package owns
  that contract.

### 3.15 Value-producing control flow

- `if` and `case` retain their statement forms and may also appear wherever an
  expression is accepted.
- A conditional expression is the compact two-value form of an `if`
  expression. It shares Boolean checking, branch narrowing, lazy evaluation,
  common-type selection, typed IR, and backend behavior with the complete
  form.
- An `if` expression must contain an `else`, even when it has one or more
  `elsif` branches. A `case` expression must be exhaustive under the ordinary
  enum or union rules; an `else` may cover the remaining alternatives. A case
  expression over an ordinary Integer or String therefore requires `else`.
- A branch must end in a result expression or transfer control with `return`,
  `break`, or `next`. Blank lines and comments after the final expression or
  transfer do not change the branch. Earlier statements execute within the
  branch scope first. The ordinary function and loop placement rules for each
  transfer still apply.
- When a result type is supplied, check the final expression of each
  value-producing branch against that type. Otherwise the branch types must
  be equivalent or admit one safe common type. The checker applies the same
  explicit Integer-to-Float widening used by ordinary assignment. It does
  not choose `Any` or synthesize a new union merely to
  combine incompatible branch results. Diverging branches are excluded from
  this common-type calculation.
- The checker represents divergence with the internal bottom type `Never`.
  When every branch diverges, the control-flow expression also has `Never`;
  otherwise its type is the common type of the value-producing branches.
  `Never` is not a source-level type name.
- Typed IR records each branch result and whether that branch diverges. Go and
  TypeScript hoist expressions containing enclosing transfers into structured
  statements and compiler-owned temporaries, preserving the function or loop
  that owns `return`, `break`, or `next`. Ruby uses native value-producing
  control flow, and the REPL propagates the same transfer directly.
- Divergence is supported in ordinary expression positions. Value-producing
  collection transformations accept statements followed by one final result
  expression, but still reject an enclosing `return`; explicit `each` remains
  the portable alternative when control must leave the transformation.
  This rule does not make loops into expressions, add values to `break` or
  `next`, or introduce additional unreachable-code diagnostics.

```trb
label := if ready
	"ready"
else
	"waiting"
end

short_label := ready ? "ready" : "waiting"

text := case result
when Result::Ok(value)
	value.to_s()
when Result::Err(error)
	return fallback(error)
end
```

### 3.16 Class member model and deferred design

- An interface describes an instance contract and cannot be constructed with
  `.new`, including through a type alias, namespace, import, or type application.
  Construct a class that explicitly implements the interface instead.
- Instance fields and instance methods are accessed through an instance. A
  method declared with `def self.name()` is a class member and is accessed
  through the class. Using either member kind through the wrong receiver is a
  compile-time error, including for imported and inherited classes.
- A `readonly` field may be assigned while its declaring object is being
  initialized, but external assignment is a compile-time error. This rule is
  retained across project imports.
- Constructor parameter defaults are evaluated before the new instance is
  available. They cannot access `self`, an `@field`, or an implicit instance
  method. Field defaults and the initializer body run with a receiver; ordinary
  instance-method parameter defaults also have their receiver.
- Class constants are runtime-initialized immutable bindings and are available
  to both instance and class methods.
- A class value is assignable to an interface only when the class explicitly
  names that interface with `implements`, or inherits that declaration from a
  superclass. Matching members alone do not create structural conformance.
  The rule applies to parameters, returns, bindings, and imported classes.
- An interface's identity includes its declaring source module and namespace.
  Import aliases preserve that identity. A same-named class or another
  interface cannot supply conformance or extra members through its spelling.
- Interfaces may declare invariant type parameters, such as
  `interface Repository<T>`. Classes implement a concrete application such as
  `class MemoryRepository implements Repository<User>`, and every interface
  method signature is checked after substituting those arguments. A generic
  class may implement an interface using its own parameter. Generic interface
  methods, interface inheritance, constraints, and variance are not implied by
  this declaration model.
- A fresh collection literal is contextually typed when an interface element
  type is expected, so `Array<Named> := [User.new()]` is valid when `User`
  implements `Named`. Existing mutable collection values remain invariant;
  an `Array<User>` binding is not assignable to `Array<Named>`.

The following class semantics remain deliberately unsettled rather than being
inferred from Go, Ruby, or TypeScript:

- portable `super(...)`, superclass constructor chaining, field initialization
  order, and the Go representation of an initialized superclass;
- method mutation effects and whether calling a mutating method requires a
  mutable receiver binding;
- variance and generic class methods;
- whether an explicit `override` marker is useful, and whether exact
  required/omittable presence can be relaxed safely;
- whether a field and method may share one source-level member name. Until a
  common backend-safe rule is chosen, portable code should use a private
  backing field such as `@_name` for a public `name()` accessor;
- whether abstract, final, or protected class members add enough value to
  justify new syntax. They are not part of the current language.

## 4. User-defined generics

- Generic declarations include payload enums, transparent type aliases,
  records, classes, interfaces, top-level functions, and instance methods:
  `enum Result<T,
  E>`, `alias DbResult<T> = Result<T, DbError>`, `record Pair<T, U>`, `class
  Response<T>`, `interface Repository<T>`, `def identity<T>(value: T): T`, and
  `response.json<T>()`.
- `alias Alias<T> = Target<T, ...>` creates a transparent alias rather than a
  nominal type. Assignment and member checking use the expanded target, while
  diagnostics, completion, and imports retain the alias. Generated signatures
  may expand it when the target language cannot represent the alias directly.
  An alias of an enum also qualifies its variants, such as
  `DbResult<Integer>::Ok(1)` and `when DbResult::Err(error)`.
- Calls, construction, and generic method selection use explicit type
  arguments in this phase. Examples are
  `Result<Integer, String>::Ok(1)` and `identity<String>("value")`. The checker
  also accepts `Box<Integer>.new(1)`, `Pair<Integer, String>.new(...)`, and
  `response.json<Todo>()`. It substitutes arguments through parameters,
  returns, fields, enum payloads, case bindings, and cross-file signatures
  before producing typed IR.
- A compiler-owned package function may define an argument-inferred type
  contract where the package API would otherwise expose target-only machinery.
  For example, `use_state(0)` from the explicit React platform package returns
  `ReactState<Integer>`. This does not add general type-argument inference to
  user-defined or native-package functions.
- Generic enum patterns omit repeated type arguments because the selector
  supplies them: a `case` over `Result<Integer, String>` uses
  `when Result::Ok(value)` and binds `value` as `Integer`.
- User-defined generic arguments are invariant. Missing, extra, and mismatched
  arguments are compile-time errors in every mode. A method type parameter may
  not duplicate one owned by its class.
- Payloadless variants of generic enums are reserved until typed singleton
  construction has a portable representation. Generic class and interface
  methods, constraints, variance declarations, and type-argument inference are
  staged work rather than implicit target-language behavior. Go output requires
  Go 1.27 and emits a generic class instance method as a native generic method.
  A target or receiver representation without native generic methods lowers
  the same checked operation through an equivalent representation.

```trb
record Pair<T, U>
	left: T
	right: U
end

class Box<T>
	@value: T

	def initialize(value: T)
		@value = value
	end

	def pair<U>(other: U): Pair<T, U>
		return Pair<T, U>.new(left: @value, right: other)
	end
end

pair := Box<Integer>.new(1).pair<String>("one")
```

### 4.1 Standard Result

- `trb/std/result` exports the portable `Result<T, E>` payload enum with
  `Ok(value: T)` and `Err(error: E)` variants. Its declaration root is imported
  explicitly with `import trb/std/result`.
- Construction and handling use the ordinary generic enum rules. The baseline
  keeps both control-flow paths visible with explicit constructors and
  exhaustive pattern matching:

<!-- trb-doc-test: specification-result-baseline -->
```trb
import trb/std/result

def unwrap(result: Result<Integer, String>): Integer
	case result
	when Result::Ok(value)
		return value
	when Result::Err(_error)
		return 0
	end
end
```

- The declaration is compiler-owned TypeRB source and passes through the same
  AST, checker, typed IR, and backend pipeline as application enums. Project
  builds emit its runtime module into the generated target tree.
- A standard-library operation may infer a `Result<T, E>` without a source
  import, for example `missing := values.try_fetch(9)`. The checker records the
  compiler-owned runtime dependencies and project compilation emits and
  imports `Result` and structured error declarations automatically. Members of
  an inferred error value remain typed without an error-package import. Source
  references to a declaration itself—including type annotations, constructors,
  and case patterns—still require an explicit import such as
  `import trb/std/result` or
  `import { IndexLookupError } from trb/std/errors`.
- Postfix propagation with `?` or `!`, implicit exceptions, and unchecked
  `unwrap` are not part of the language. Callable names may still end in `?`
  or `!`; those suffixes are ordinary naming conventions. Recoverable failure
  remains an ordinary `Result` value.

### 4.2 Result control flow

- The exact lowercase words `try` and `catch` are reserved for Result control
  flow in authored declarations and bindings. Longer callable names such as
  `try_fetch` and `catch?` remain ordinary names.
- Prefix `try expression` requires the compiler-owned `Result<T, E>` or a
  transparent alias. It evaluates the operand once. `Ok(value)` makes the
  expression produce `value: T`; `Err(error)` returns a new Err from the
  nearest compatible Result-returning function or compiler-declared structured
  Result boundary.
- The operand error type must be assignable to the enclosing Result error type
  using the ordinary safe assignment conversions. TypeRB has no implicit
  error-mapping protocol. Use `catch` and construct the outer error explicitly
  when the types are incompatible.
- Prefix `try` binds to its immediate postfix expression chain before binary
  operators. It is not permitted at module or REPL top level, in a non-Result
  function, or inside a value-producing collection transformation. Ordinary
  `each` remains transparent to the enclosing function boundary.
- `expression catch |error| ... end` also evaluates its Result operand once.
  `Ok(value)` produces `value: T`. On `Err(error)`, the immutable binding has
  type `E` and the handler must either produce a value assignable to `T` or
  transfer control with `return`, `break`, or `next` to a valid lexical owner.
  `catch` handles only `Result::Err`; it does not intercept a target-language
  exception, Promise rejection, or panic.
- In the initial grammar, `catch` wraps a complete statement value or the
  complete result of a compiler-declared call block. A structured Result call,
  and its optional direct `try` or `catch` wrapper, must be the direct value of
  a variable declaration or return. Arbitrary argument, collection-element,
  and member-chain composition is reserved until application evidence requires
  it.
- A discarded standard Result is a compile error. This required-use rule
  covers bare Result expression statements and unread local Result bindings,
  including names beginning with `_`. `try`, `catch`, exhaustive `case`,
  `return`, passing, and storing the value are explicit handling or ownership
  transfer. The rule is intentionally shallow: it does not recursively inspect
  containers or perform whole-program liveness analysis. The REPL top level is
  exempt because it displays the Result value.
- An operation with no success value uses `Result<Unit, E>`. TypeRB does not
  add an implicit Unit success, a one-argument Result shorthand, or a
  zero-argument `Ok()` constructor.
- Typed IR represents Result branching and structured boundaries explicitly.
  Backends may choose a native representation internally, but source control
  flow is identical in Go, Ruby, and TypeScript modes.

### 4.3 Test declarations

- A project test file has the suffix `_test.trb`. Ordinary builds and runs do
  not emit or execute these files; configured-project `trb check`, `trb lsp`,
  and `trb test` validate them with the complete project. A config-free
  file-root closure excludes imported test modules, while a test file selected
  as the language-server entry is still analyzed.
- The portable `trb/std/test` package exports `describe`, `test`, `expect`,
  `expect_ok`, and `expect_err`. Test DSL functions are available only through
  explicit named imports.
- A test file has one or more top-level `describe("literal") do ... end`
  declarations. A suite contains only nested `describe` and `test`
  declarations. A `test` must be nested inside a suite.
- Suite and test names are nonempty String literals. Their slash-separated
  nesting path is the stable full test name used by name patterns and tools.
  Duplicate full names in one file are an error.
- Suite and test blocks take no parameters. Test bodies otherwise use ordinary
  statements, helpers, Results, and imports. Tests may compare a complete
  Result with `expect`, extract its payload with `expect_ok` or `expect_err`, or
  inspect branches with exhaustive `case`. The test package does not add an
  implicit Result boundary, change language scoping, or introduce implicit
  setup state.
- `return`, `break`, and `next` cannot transfer control across a `describe()` or
  `test()` block boundary. A nested function still owns its own `return`, and
  a `while` or iteration inside a test body still owns its local `break` and
  `next` statements.
- `expect<T>(actual)` preserves `T` in `Expectation<T>`. An assertion failure
  aborts the current case, records the assertion's `.trb` location, and does
  not abort subsequent cases.
- Assertion messages use a portable diagnostic display, not target-language
  source, JSON serialization, or a user-defined `to_s`/inspection method.
  Records and classes use their authored declaration and field names, for
  example `Point(x: 1, y: 2)`. Field order is declaration order; JSON field
  attributes do not rename diagnostic fields. Generic arguments are omitted.
  Names include authored module nesting; when separate source modules declare
  the same name, their canonical import paths disambiguate it, for example
  `geometry/point::Point(x: 1, y: 2)`. Import aliases do not change this name.
  This does not define the unsettled superclass initialization semantics below.
- Value-carrying enums use `Shape::Circle(2)` and `Result::Ok(1)`, with payloads
  in declaration order; a zero-payload variant of such an enum is
  `Shape::Empty`. A wholly payloadless enum displays its quoted member name,
  and a raw-value enum displays its declared String or Integer raw value.
  Transparent aliases and newtypes display their underlying value. Diagnostic
  text does not establish type identity or equality.
- Scalars display as `nil`, `true`, `false`, decimal Integers, or shortest
  round-tripping decimal Floats without an exponent or redundant `.0`.
  Negative Float zero is `-0`; nonfinite Floats are `NaN`, `Infinity`, and
  `-Infinity`. Strings and Symbols use double quotes, JSON-style escapes for
  quotes, backslashes and U+0000–U+001F, and otherwise retain Unicode characters.
  Arrays use `[1, 2]`, Bytes use `Bytes[65, 66]`, integer ranges use `1..3` or
  `1...3`, and Hashes use `{"a" => 1}`. Hash keys are sorted by numeric value
  or Unicode scalar order before rendering. Functions display as `<function>`;
  opaque host values display as `<value>`, without host addresses or getters.
- Each displayed value is bounded independently: at most 128 Unicode scalars
  per String/Symbol, 16 items or fields per container/nominal value, eight
  levels starting with the root at depth zero, and 256 visited non-nil values.
  Hash keys have their own scalar display budget. Reaching a depth or value
  budget emits `...`; excess items add a final `...` item, and truncated strings
  append `...` after their closing quote. A reference to an active ancestor is
  `<cycle>`; shared values outside the active ancestor path display normally.
  The depth/value bound takes precedence over cycle detection.
- `expect_ok<T, E>(actual: Result<T, E>)` returns the `Ok` payload and fails the
  current case if `actual` is `Err`. `expect_err<T, E>(actual: Result<T, E>)`
  returns the `Err` payload and fails if `actual` is `Ok`. Standard Result type
  aliases are accepted. A failure records the helper call's `.trb` location.
- `trb test` accepts zero or more `_test.trb` file and directory paths below
  the configured `sourceDir`. Directories select test files recursively,
  multiple paths form a union, and no paths select every project test. Shell
  expansion may supply multiple paths; the CLI does not interpret glob syntax.
  A focused run compiles all production files and only the selected test files.
  `-t` and `--test-name-pattern` apply a Go regular expression to full test
  names after path selection. The command creates a temporary entrypoint,
  orders selected test roots by ascending canonical module path, and initializes
  their dependency closures exactly once before any test body executes. All
  production files remain checked; production modules outside those closures do
  not execute merely because they were checked. Name-pattern filtering selects
  test bodies after module initialization. A failure returns a nonzero status.
  Application `main()` entrypoints are suppressed for this compilation only.
