# TypeRB 1.0 capability map

This catalog is a working proposal for the capabilities TypeRB should have by
1.0. The target is intentionally revisable: items may be split, combined,
added, removed, or reworded as real projects clarify what the language needs.
It is not a release promise. The [v0.5 feature contract](v0.5-feature-contract.md)
defines the release gate for v0.5.0 separately.

The map compares that proposed target with publicly documented behavior. Each
capability has equal weight regardless of implementation effort. Only
**Available** items count as complete; **Partial** remains visible as a separate
segment and is not converted into a subjective fraction.

- **Available**: the stated 1.0 capability is documented and usable now.
- **Partial**: a meaningful implementation exists, but the stated 1.0 scope is
  incomplete.
- **Planned**: the capability belongs in the proposed 1.0 set but has no
  sufficient public implementation yet.
- **Exploring**: the need is visible, but the 1.0 shape still requires design or
  inventory.

TypeRB is in alpha. The language, standard library, official packages, generated
output, commands and protocols may change without compatibility aliases or a
migration path. A stricter policy begins only when a later stability stage is
declared.

An initial beta requires all of the following:

- A representative API and frontend can be built, tested, edited and deployed
  without changing generated code.
- Compiler errors and runtime failures point to TypeRB source.
- Builds and dependency resolution are reproducible in CI.
- The formatter, compiler, test runner and language server are stable enough for
  daily use on a project with several packages.
- Every supported mode has an end-to-end conformance suite and documented access
  to platform-specific features.

See the [language specification](specification.md) for confirmed semantics and
the linked guides for implemented behavior. Update this
catalog when merged public behavior changes a capability state or when the
proposed 1.0 set is reviewed; do not use it to show current task scheduling.
