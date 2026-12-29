# MODFLOW 6 specification

This document describes the MODFLOW 6 specification in `modflow_devtools.spec`. The specification separates the encoding-free logical model and constraints of a MODFLOW 6 simulation from how components are encoded in external files or runtime memory.

- [Overview](#overview)
  - [Architecture](#architecture)
  - [Package layout and consumers](#package-layout-and-consumers)
  - [Versioning](#versioning)
- [Logical specification](#logical-specification)
  - [Simulation graph](#simulation-graph)
  - [Roles](#roles)
  - [Option catalog](#option-catalog)
  - [Logical concepts](#logical-concepts)
  - [Relational constraints](#relational-constraints)
  - [Validation](#validation)
- [Input-file format](#input-file-format)
  - [Components](#components)
  - [Blocks](#blocks)
  - [Fields](#fields)
  - [Dimensions](#dimensions)
  - [Local primary and foreign keys](#local-primary-and-foreign-keys)
  - [JSON Schema and block rendering](#json-schema-and-block-rendering)
- [Runtime memory format](#runtime-memory-format)
  - [Component memory specs](#component-memory-specs)
  - [Runtime dimensions](#runtime-dimensions)
  - [Memory variable attributes](#memory-variable-attributes)
  - [Memory catalog validation](#memory-catalog-validation)
- [NetCDF profile](#netcdf-profile)
- [Appendix: Design rationale and formal foundations](#appendix-design-rationale-and-formal-foundations)

## Overview

A MODFLOW 6 simulation consists of interacting components: a root simulation, a temporal discretization (TDIS), hydrologic process models, model-to-model exchanges, numerical solutions, packages, and utility files. A single logical concept can have multiple input representations. For example, areal recharge can be written as a list-based package (`gwf-rch`) or a layer-array package (`gwf-rcha`), and a single entity's attributes can be split across files, as when `sim-nam` records an exchange's two endpoint models outside the exchange file.

### Architecture

The specification separates MODFLOW 6 metadata into a logical specification and encoding-specific format specifications. Each part answers a distinct question and serves a distinct set of consumers:

| Part | Question | Location | Format |
|---|---|---|---|
| **Logical specification** | What is a simulation, and when is it valid? Entities, graph relationships, roles, option classifications, multi-variant concepts, and relational constraints. | `modflow_devtools/spec/logical/` | Declarative TOML and stratified Datalog (`constraints.dl`) |
| **Input-file format** | How are components serialized to MF6 ASCII and binary input files? | `modflow_devtools/spec/formats/mf6_files/` | Per-component TOML / JSON |
| **Runtime memory format** | How does MF6 expose components in the Memory Manager and BMI? | `modflow_devtools/spec/formats/mf6_memory/` | Per-component TOML / JSON |
| **NetCDF profile** | How are components serialized to CF/UGRID NetCDF files? | Reserved (`formats/mf6_netcdf/`) | Convention profile |

### Package layout and consumers

```text
modflow_devtools/spec/
├── logical/
│   ├── simulation.toml       # Top-level entity graph and model type metadata
│   ├── roles.toml            # Cross-component role interfaces and implementations
│   ├── options.toml          # Canonical option catalog (logical/layout/directive/mixed)
│   ├── concepts/             # Concept overrides (~20 files where logical != file layout)
│   ├── constraints.dl        # Cross-component derived relations and invariants
│   └── rules/                # Datalog parser, static type-checker, and SQLite compiler
└── formats/
    ├── mf6_files/            # Lean per-file input IDL + schema.json
    └── mf6_memory/           # Decoupled runtime memory IDL + schema.json
```

Each downstream consumer reads only the parts it needs:

- **MODFLOW 6 (`mf6ivar`, IDM)** reads `formats/mf6_files/`. Input parsing, Fortran IDM tables, and input-guide templates do not carry cross-component validation rules or runtime API catalogs.
- **`modflowapi` and BMI/XMI clients** read `formats/mf6_memory/` together with `logical/`. For every runtime variable, a client can determine whether it is safe to write, when MF6 overwrites it, what logical quantity it represents, and whether an active layout option changes its interpretation.
- **FloPy 4 and standalone validators** read both `logical/` and `formats/mf6_files/`: the input-file IDL for parsing, writing, and code generation; the logical model for object-model relations, xarray encoding separation, and layout conversions (`RCH` / `RCHA`, `WEL` / `WELG`); and the Datalog constraints for cross-component validation.

### Versioning

Each specification (`logical/`, `formats/mf6_files/`, `formats/mf6_memory/`) tracks its own Semantic Versioning `schema_version` (`CURRENT_LOGICAL_VERSION`, `CURRENT_FILE_SPEC_VERSION`, `CURRENT_MEMORY_SPEC_VERSION`), starting at `0.1.0` and promoting to `1.0.0` when stable. These schema versions evolve independently of each other and of the `modflow-devtools` package version.

## Logical specification

`modflow_devtools/spec/logical/` describes the encoding-free domain model and invariants of a MODFLOW 6 simulation. About 90% of components have a 1:1 correspondence between their logical fields and their input-file fields. Rather than duplicating every component definition, the logical specification defines the simulation-level entity graph, cross-component roles, the canonical option catalog, concept overrides where logical structure diverges from file layout, and relational constraints in `constraints.dl`. Every other component projects 1:1 from `formats/mf6_files/`, filtered by option labels.

Load the logical specification with `modflow_devtools.spec.load_logical()` and its constraints with `modflow_devtools.spec.load_rules()`.

### Simulation graph

`logical/simulation.toml` defines two top-level tables: `entities` and `models`.

Each entry in `[entities.<name>]` declares a node in the simulation graph:

- `singleton`: `bool` (default `false`). Whether at most one instance exists within its owner.
- `owner`: `string | [string]` (default `[]`). Valid owning entity types. Empty only for `simulation`.
- `key`: `string | {column, scope} | null` (default `null`). Primary identifier of the entity within its owner.
- `arrows`: `{string: string}` (default `{}`). Typed references to other entities, either a single entity name (e.g., `model1 = "model"`) or a set target (`models = "set<model>"`).
- `attrs`: `{string: string}` (default `{}`). Scalar logical attributes owned by the entity (e.g., `exchange_type = "string"`, `feature = "integer"`).
- `description`: `string | null` (default `null`). Human-readable summary.

The simulation graph contains nine entities: `simulation`, `tdis`, `model`, `exchange`, `solution`, `package`, `spc`, `table`, and `utility`. For example, `exchange` owns `model1` and `model2` arrows directly, even though MODFLOW 6 writes those two model names inside `sim-nam`:

```toml
[entities.exchange]
owner = "simulation"
attrs = { exchange_type = "string" }
arrows = { model1 = "model", model2 = "model" }

[entities.spc]
owner = "package"
attrs = { mixed = "bool" }
arrows = { flow_package = "package" }
```

Each entry in `[models.<component>]` records logical model-type metadata (kept out of per-file `*-nam` input specs):

- `dependent_variable`: `string | null` (default `null`). Computed state variable name (e.g., `"head"` for `gwf-nam`, `"concentration"` for `gwt-nam`, `"temperature"` for `gwe-nam`, `"stage"` for `chf-nam` and `olf-nam`, `null` for `prt-nam`).
- `solution`: `"sln-ims" | "sln-ems" | null` (default `null`). Required numerical solution type.
- `discretizations`: `[string]` (default `[]`). Valid discretization package components for the model type (e.g., `["gwf-dis", "gwf-disv", "gwf-disu"]`).

### Roles

`logical/roles.toml` defines cross-component interfaces (roles) used when a reference target can be one of several component types.

Each entry in `[roles.<name>]` specifies:

- `key_kind`: `"index" | "pk" | "ncpl_align" | "obs_dispatch"`. What kind of key the role exposes.
- `gate_option`: `string | null` (default `null`). Option that must be enabled on a component for it to participate in the role (e.g., `"mover"` for mover roles).
- `description`: `string | null` (default `null`).
- `implementations`: `{component: RoleImpl}`. Per-component mapping specifying how each component implements the role.

A `RoleImpl` is written as a shorthand string or an inline table with exactly one source key (`path`, `bound`, or `kind`) and an optional `when` option override:

- `"block.field"` or `{path = "block.field"}`: a local primary-key column (e.g., `"packagedata.ifno"`, `"outlets.outletno"`).
- `"<=dim"` or `{bound = "dim"}`: 1-based positional indices from `1` to `dim` (e.g., `"<=maxbound"`, `"<=nlakeconn"`, `"<=ngwfnodes"`).
- `"ncpl"` or `"observations"` (or `{kind = "..."}`): cell-column alignment for layer-array packages (`gwf-rcha`, `gwf-evta`) or observation-type dispatch from `[observations]`.

The five roles in MODFLOW 6 are:

| Role | `key_kind` | `gate_option` | Purpose |
|---|---|---|---|
| `mover_provider` | `index` | `mover` | Packages supplying water, mass, or energy to `gwf-mvr`. |
| `mover_receiver` | `index` | `mover` | Advanced packages receiving diverted water, mass, or energy from `gwf-mvr`. |
| `bound` | `index` | none | Packages exposing 1-based boundary indices referenced by list-based `utl-spc`. |
| `layer_array_bound` | `ncpl_align` | none | Layer-array packages (`gwf-rcha`, `gwf-evta`) paired with array-based `utl-spca`. |
| `observable` | `obs_dispatch` | none | Components declaring observation types dispatched by `utl-obs`. |

### Option catalog

`logical/options.toml` classifies every option field across all MODFLOW 6 components in one canonical catalog.

Each entry in `[options.<name>]` declares:

- `label`: `"logical" | "layout" | "directive" | "mixed"`.
  - `logical`: changes the physical or mathematical problem solved by MODFLOW 6 (e.g., `newton`, `perched`, `mover`, `surf_rate_specified`).
  - `layout`: changes only how input data is encoded or stored, without changing the underlying model (e.g., `readasarrays`, `readarraygrid`, `k22overk`, `storagecoefficient`, `modelnames`, `local_xy`).
  - `directive`: controls output, diagnostics, or runtime I/O behavior without changing the physical solution (e.g., `print_input`, `save_flows`, `obs_filerecord`, `nogrb`).
  - `mixed`: changes both data encoding and numerical formulation (`head_based` in `gwf-csub`).
- `attributes`: `["schema" | "binding", ...]` (default `[]`). Orthogonal structural flags: `schema` marks options that switch other fields on via `when` (e.g., `boundnames`, `surf_rate_specified`); `binding` marks options that attach child files or activate cross-component bindings (e.g., `mover`, `obs_filerecord`, `ts_filerecord`).
- `stage`: `"none" | "constant" | "edit" | "run"` (default `"none"`). When a derived value controlled by this option can be resolved: `constant` (class-level), `edit` (static inputs available before running MF6, such as `k22overk` or `storagecoefficient`), or `run` (depends on simulated state, such as `local_z` or `auxmultname`). A `layout` option cannot have `stage = "run"`.
- `overrides`: `{component: {label, attributes, stage, notes}}` (default `{}`). Per-component overrides when the same option name plays a different role on a specific component.
- `notes`: `string | null` (default `null`).

Tools use `options.toml` to separate logical model data from layout/directive encoding metadata (for example, placing `logical`/`mixed` options in xarray `Dataset.attrs` and `layout`/`directive` options in `Dataset.encoding`, or ignoring `layout`/`directive` options during logical equivalence comparisons).

### Logical concepts

`logical/concepts/*.toml` contains ~20 concept files covering component families where logical semantics differ from per-file input layout:

- Variant families sharing one logical concept (`recharge` for `gwf-rch`/`gwf-rcha`, `evap` for `gwf-evt`/`gwf-evta`, `spc` for `utl-spc`/`utl-spca`, grid-array stress pairs `chd`/`chdg`, `drn`/`drng`, `ghb`/`ghbg`, `riv`/`rivg`, `wel`/`welg`).
- Cross-component or static layout encodings (`npf` for `k22overk`/`k33overk` spanning `utl-tvk`, `sto` for `storagecoefficient` spanning `utl-tvs`, `mvr` for `modelnames`, `csub`, `dfw`, `prt_prp`, `prt_oc`, `solver`).
- Advanced packages with feature-keyed settings (`lak`, `maw`, `sfr`, `uzf`).

Each concept file declares:

- `name`: unique concept identifier.
- `entity`: entity name from `simulation.toml` (default `"package"`).
- `period_representation`: `"snapshot" | "per_array" | "delta" | "sparse_table" | null`. Logical time-varying representation.
- `variants`: list of `VariantLens` entries (`component`, optional `discriminator` option, `lens_kind` in `syntactic | cross_component | computed | partial`, and `partial_conditions` stating when a lossless round trip to that variant is valid).
- `derived_attrs`: list of `DerivedAttr` entries (`name`, `stage`, optional `option`, `depends_on`, `description`).
- `layout_lenses`: list of `LayoutOptionLens` entries (`option`, `lens_kind`, `stage`, `spans_components`, `description`).

Every concrete component belongs to at most one concept. Calling `logical.resolve(file_specs)` produces a `LogicalComponent` for every component in `file_specs`, mapping each to its entity, concept (if any), roles, and partitioned option lists (`logical_options`, `layout_options`, `directive_options`, `mixed_options`).

### Relational constraints

`logical/constraints.dl` (with its compiler in `logical/rules/`) expresses cross-component relations and simulation-wide invariants in a small, non-Turing-complete Datalog subset. Every rule is statically type-checked against the logical schema and input-file specs and compiles mechanically to SQLite `STRICT` tables and views.

#### Rule language

A `.dl` file consists of comments (`% ...`), optional rule metadata annotations, and Horn clauses of the form:

```prolog
head(x, y) :- body_lit_1, body_lit_2, ... .
```

The subset supports:

- **Positive atoms**: `pred(t1, t2, ...)` where each term is a variable (`x`), wildcard (`_`), string literal (`"gwf-mvr"`), integer literal (`0`), or float literal (`0.0`).
- **Stratified negation**: `!pred(t1, t2, ...)`. Cycles through negation are rejected statically.
- **Comparisons**: `x = y`, `x != y`, `x < y`, `x <= y`, `x > y`, `x >= y`.
- **Set membership**: `x in {"exg-gwfgwt", "exg-gwfgwe"}`.
- **Linear recursion**: a predicate may depend on itself positively (such as `sfr_reaches` for reachability and cycle detection), compiled to SQL `WITH RECURSIVE` CTEs.
- **Range restriction (safety)**: every head variable and every variable inside a negated atom, comparison, or `in` test must be bound by a positive atom in the same rule body.

No arithmetic functions, aggregations, user-defined functions, or side effects are permitted, so evaluation always terminates.

#### Rule metadata

Error predicates (conventionally named `err_*`) carry annotations immediately preceding the first rule defining the predicate:

```prolog
@severity error
@kind reference
@message "Exchange {exg} references unknown model {m}"
err_exchange_unknown_model(exg, m) :-
    exchange_model(exg, m),
    !model(m, _, _).
```

- `@severity`: `"error"` or `"warning"`.
- `@kind`: constraint category tag (such as `reference`, `option_coherence`, `co_occurrence`, `consistency`, `uniqueness`, `domain`, `shape`, `conditional`, `layout`, or `structural`).
- `@message`: format template whose `{var}` placeholders must match the head variables of the predicate.

#### Base predicates and derived relations

`build_rule_schema(logical, file_specs)` defines the fixed schema of base tables (EDB predicates) with typed columns (`text`, `int`, `real`):

- **Spec-derived metadata tables** (seeded once from `logical/` and `formats/mf6_files/`): `role_impl`, `model_type_spec`, `model_dis_type`, `exchange_type_spec`, `apt_component`, `obs_form`.
- **Simulation instance tables** (populated from a simulation): `model`, `exchange`, `solution`, `solution_model`, `package`, `pkg_option`, `pkg_dim`, `model_grid_dim`, `hpc_partition`, `cxs_ref`, `ssm_source`, `ssm_fileinput`, `spc_entry`, `mvr_pkg`, `mvr_period`, `obs_entry`, `sfr_conn`, `cell_geom`, `cell_prop`, `dis_cell`, `bound_cell`.

From these base tables, `constraints.dl` derives graph relations once and reuses them across all checks:

- `flow_model(tm, fm)`: pairs a transport model `tm` with its flow model `fm` via `exg-gwfgwt` or `exg-gwfgwe`.
- `exchange_model(exg, m)`: either endpoint model of an exchange.
- `mvr_model(mvr_owner, m)`: models visible to a mover (the owning model, or both models of an owning exchange).
- `plays_role(owner, p, role)` and `mover_enabled(m, p)`: dynamic role membership checked against `role_impl` and `pkg_option`.
- `apt_paired(tm, fp)`: whether flow package `fp` has an advanced transport package paired with it in `tm`.
- `sfr_reaches(m, p, a, b)`: transitive downstream reachability in SFR networks.

The rules check simulation graph integrity, SSM/SPC pairing and mutual exclusion, MVR package/mover/provider/receiver validity, all `utl-obs` target/type/ID/boundname checks, option coherence (such as NPF `PERCHED` with `NEWTON`), package co-occurrence (`MVR` with `MVT`/`MVE`, `LKT`/`SFT`/`MWT`/`UZT` with their flow counterparts, exchange grid agreement), and structural checks (cell top/bottom elevation and SFR reach acyclicity).

#### Static checking and SQLite compilation

- `load_rules()` parses `logical/constraints.dl` into a `RuleProgram`.
- `analyze_rules(program, schema)` / `check_rules_strict(program, schema)` verify arity, column types, range restriction, stratified negation, recursion safety, and `@message` placeholders. This catches join typos and schema drift at spec-build time rather than silently returning empty views at runtime.
- `compile_sqlite_ddl(schema, program)` generates `STRICT`, `COLLATE NOCASE` SQLite DDL for all base tables and derived views (with `WITH RECURSIVE` for recursive predicates).
- `component_ddl(component, logical)` generates per-component SQLite `STRICT` table DDL directly from an input-file component definition.
- `create_sqlite_db(schema, program)` creates an in-memory SQLite database pre-seeded with the spec metadata tables.
- `evaluate_sqlite(conn, program, analysis)` queries all `err_*` views and returns typed `RuleViolation` records; `diagnose_views(conn, program, analysis)` reports row counts per view for coverage diagnostics.

### Validation

`validate_logical(logical, file_specs)` and `check_logical_strict(logical, file_specs)` verify structural consistency between the logical specification and `formats/mf6_files/`:

- Every non-`developmode` option field across all components exists in `logical/options.toml`.
- Every `File.hosts` entry in `formats/mf6_files/` names a declared attribute, arrow, or key on the target entity in `simulation.toml` and a sibling column in the enclosing record.
- Every `RoleImpl` references an existing component, a valid local `block.field` primary key or visible dimension, and a valid `gate_option` on that component.
- Every concept variant names a valid component and every `layout_lenses` option has label `layout` or `mixed`.

## Input-file format

`modflow_devtools/spec/formats/mf6_files/` is a lean per-file encoding IDL for MODFLOW 6 ASCII and binary input files. It contains only what parsers, writers, code generators, `mf6ivar`, and IDM need to read, write, and render a component file.

Cross-component foreign keys, role declarations (`keys`), prose `RULES`, parameter passing (`params`, `File.args`), model-type metadata (`solution`, `dependent_variable`), and runtime memory catalogs (`memory`, `runtime_dims`) do not appear in `formats/mf6_files/`; they live in `logical/` and `formats/mf6_memory/`.

### Components

A component definition has type `"simulation"`, `"model"`, or `"package"`.

#### Shared attributes

- `type`: `"simulation" | "model" | "package"`. Required.
- `name`: `string`. Required. Hyphenated stem (e.g., `"sim-nam"`, `"gwf-chd"`).
- `blocks`: `{string: Block} | null` (default `null`). Input blocks in file order.
- `parent`: `null | "*" | string | [string]` (default `null`). Valid parent components.
  - `null`: root only (`simulation`).
  - `"*"`: any parent component.
  - A selector string or list of terms naming component types (`"simulation"`, `"model"`, `"package"`), subtypes (`"solution"`, `"exchange"`, `"stress"`, `"advanced"`, `"utility"`), or concrete component names (e.g., `"gwf-nam"`).
- `ftype`: `string | null` (default `null`). File-type token in name files and file records (e.g., `"GWF6"`, `"DIS6"`, `"RCH6"`, `"GWF6-GWF6"`). Variants share their base component's token (`gwf-rch` and `gwf-rcha` both use `"RCH6"`; MF6 distinguishes them by `READASARRAYS`/`READARRAYGRID`). `null` only for `sim-nam`.
- `developmode`: `bool` (default `false`). Marks unreleased components allowed only in develop-mode builds. If a model sets `developmode = true`, its exchanges and exclusive packages must also set it.
- `schema_version`: `string | null` (default `CURRENT_FILE_SPEC_VERSION`). Input-file format schema version. All non-null versions in a loaded `Mf6FileSpecs` must agree.
- `dims`: `{string: InputDim} | null` (default `null`). Named parse-time dimensions resolvable from input fields. See [Dimensions](#dimensions).
- `observations`: `{string: ObservationField} | null` (default `null`). Observation types accepted in an attached `utl-obs` file, keyed by lower-case observation type name. Each entry is an untagged field describing the ID (and optional ID2) tokens following the observation type.

#### Component types

- **Simulation** (`type = "simulation"`): root of the file hierarchy (`parent = null`).
- **Model** (`type = "model"`): hydrologic process model name file (e.g., `gwf-nam`, `gwt-nam`). Model-level logical metadata (`solution`, `dependent_variable`, `discretizations`) lives in `logical/simulation.toml`.
- **Package** (`type = "package"`): any other input component. Adds two package-specific attributes:
  - `multi`: `bool` (default `false`). Whether multiple instances may attach to the same parent.
  - `subtype`: `"solution" | "exchange" | "stress" | "advanced" | "utility" | null` (default `null`). Functional grouping used by `parent` selectors, `File.component` selectors, and code generation.

### Blocks

A block represents a `BEGIN <name>` / `END <name>` section in an MF6 input file.

#### Attributes

- `name`: `string`. Required. Block delimiter name.
- `fields`: `{string: InputField}` (default `{}`). Fields in definition order.
- `header`: `BlockHeader | null` (default `null`). Present when a token attaches to the `BEGIN` line (e.g., `BEGIN PERIOD <iper>`), which means the block may repeat (`Block.repeats` is `true` iff `header` is not `null`).
- `write_if_empty`: `bool` (default `false`). Whether a writer must emit an empty `BEGIN`/`END` block when all fields are absent (for example, `options` on components where MF6 expects the block).

A block's optionality is derived: a block is optional if and only if all of its fields are optional.

#### `header`

`BlockHeader` specifies the header token and how repeated occurrences behave across gaps and empty blocks:

- `field`: `InputField`. Required. The token appended to the `BEGIN <name>` line (e.g., `iper` with `index = true`, or `group_num` without `index`).
- `persistence`: `"none" | "replace" | "per_array" | "per_setting"` (default `"none"`). Defines how values carry forward across stress periods or repeated blocks:
  - `"none"`: occurrences do not fill forward across missing headers (`solutiongroup`, `utl-obs` `continuous`, `utl-tas` `time`).
  - `"replace"`: each present period block replaces the entire prior period state (list-based stress packages, `gwf-hfb`, `gwf-csub`, `gwf-mvr`, `prt-prp`, output control).
  - `"per_array"`: each present period block updates only the named arrays it contains (`READASARRAYS` and `READARRAYGRID` packages).
  - `"per_setting"`: each present period block updates only the named settings or addressed rows it contains (advanced packages, `utl-spc`, `utl-tvk`, `utl-tvs`, `*-sto`).
- `empty_clears`: `bool` (default `false`). Whether an explicit empty block (`BEGIN PERIOD k` / `END PERIOD`) clears active state.
  - `true` for `"replace"` blocks and for `READARRAYGRID` (`"per_array"`) packages (`gwf-chdg`, `gwf-welg`, etc.).
  - `false` for `"none"`, `"per_setting"`, and `READASARRAYS` (`"per_array"`) packages (`gwf-rcha`, `gwf-evta`, `utl-spca`).

When a repeating period block holds a single list field, that list is uniformly named `stress_period_data`.

#### Field ordering

Within a block, tagged fields must precede untagged fields. Tagged fields may appear in any order in an input file; untagged fields must appear in definition order. An untagged list has no leading keyword, so it must be the last field in its block and a block may contain at most one untagged list. A tagged list (whose item begins with a static or dynamic keyword) may appear anywhere among tagged fields.

### Fields

Every field is a tagged union discriminated by `type`.

#### Shared attributes

- `name`: `string`. Required.
- `type`: `"keyword" | "string" | "integer" | "double" | "cellid" | "file" | "array" | "record" | "union" | "list"`. Required.
- `longname`: `string | null` (default `null`). Descriptive name for NetCDF and documentation.
- `description`: `string | null` (default `null`). Detailed description.
- `optional`: `bool` (default `false`). Whether the field may be omitted. Combined with `when`, `optional = false` means required whenever the gating option is set, and `optional = true` means allowed only when the gating option is set.
- `when`: `string | null` (default `null`). Local option identifier in the component's `options` block that switches this field on (or on an observation field, an option on the component declaring the observation).
- `default`: `Any | null` (default `null`). Optional default value.
- `developmode`: `bool` (default `false`). Feature flag for unreleased fields.
- `netcdf`: `bool` (default `false`). Whether the field may be supplied via NetCDF input.
- `tagged`: `bool` (default `true`). Whether the field begins with its own keyword token in the input file. Derived (never declared) on `keyword` (always `true`), `record` (whether its first field is tagged or a dynamic keyword), `union` (whether every arm is tagged), and `list` (whether its item is tagged).
- `deprecated`: `string | null` (default `null`). MF6 version in which the field was deprecated.
- `removed`: `string | null` (default `null`). MF6 version in which the field was removed.

#### Scalars

##### `keyword`

Boolean flag represented by keyword presence.

- `aliases`: `[string]` (default `[]`). Alternative spellings accepted by MF6.

##### `string`

- `valid`: `[string] | null` (default `null`). Permitted enumeration values.
- `case_sensitive`: `bool` (default `false`). Preserves case instead of MF6's default uppercasing.
- `time_series`: `bool` (default `false`). Accepts a time-series name referencing `utl-ts`.
- `pk`: `PrimaryKey | null` (default `null`). Local primary key of a list item record.
- `fk`: `ForeignKey | null` (default `null`). Local foreign key (see [Local primary and foreign keys](#local-primary-and-foreign-keys)).
- `dynamic`: `bool` (default `false`). Marks the first untagged string of a record as a dynamic keyword whose valid keywords come from its local `fk` target (e.g., `options.auxiliary` in `gwf-rcha`).

##### `integer`

- `valid`: `[int] | null` (default `null`). Permitted integer values.
- `time_series`: `bool` (default `false`). Accepts a `utl-ts` time-series name.
- `index`: `bool | "signed"` (default `false`). Marks 1-based file indices translated to 0-based indices in Python. `"signed"` indicates a 1-based magnitude with a separate sign (e.g., SFR reach connections).
- `pk`: `PrimaryKey | null` (default `null`). Local primary key of a list item record.
- `fk`: `ForeignKey | null` (default `null`). Local foreign key or local bound (`<=dim`).
- `allow_zero`: `bool` (default `false`). Requires `index = true` and an `fk`; allows `0` to mean "no row" (e.g., `gwf-lak` `outlets.lakeout`, `gwf-uzf` `packagedata.ivertcon`).

##### `double`

- `time_series`: `bool` (default `false`). Accepts a `utl-ts` time-series name.

##### `cellid`

Grid cell reference consisting of `ncelldim` 1-based integers (layer/row/column for DIS, layer/cell2d for DISV, node for DISU). Valid only as a column in a list item or in an observation field.

- `model`: `"model1" | "model2" | null` (default `null`). Which model's grid determines `ncelldim`.
  - `null`: the component's own model.
  - `"model1"` or `"model2"`: the first or second endpoint model of an exchange (`Exchange.model1` / `Exchange.model2` in `logical/simulation.toml`). Required on all cellids in exchange components and used by `gwf-gnc` (which maps both to the owning model when attached to a single model).
- `allow_zero`: `bool` (default `false`). Allows all-zero cellids to mean "no cell" (`gwf-sfr` `packagedata.cellid`, `gwf-gnc` `cellidsj`).

##### `file`

Path to an external input or output file. Leading keywords (such as `OBS6` or `TAB6`) are sibling `keyword` fields in an enclosing `record`.

- `direction`: `"in" | "out"`. Required.
- `mode_keyword`: `bool` (default `true`). Whether `FILEIN` or `FILEOUT` precedes the path.
- `component`: `string | [string] | null` (default `null`). Target component selector for input files (`direction = "in"`).
- `component_ftype`: `string | null` (default `null`). Sibling `string` field naming the target component's `ftype` token (e.g., `mtype`, `exgtype`, `ftype`).
- `hosts`: `{string: string} | null` (default `null`). Maps logical attribute or arrow names of the child entity (from `logical/simulation.toml`) to sibling columns serialized on this parent binding row:

```toml
# sim-nam: Exchange.(model1, model2) serialized on the EXCHANGES row
[blocks.exchanges.fields.exchanges.item.fields.exgfile]
type = "file"
direction = "in"
mode_keyword = false
component = "exchange"
component_ftype = "exgtype"
hosts = { model1 = "exgmnamea", model2 = "exgmnameb" }

# gwt-ssm: Spc.(flow_package, mixed) serialized on the FILEINPUT row
[blocks.fileinput.fields.fileinput.item.fields.spc6_filename]
type = "file"
direction = "in"
component = ["utl-spc", "utl-spca"]
hosts = { flow_package = "pname", mixed = "mixed" }
```

`hosts` unifies all seven split-file bindings in MODFLOW 6: `sim-nam` (`models`, `exchanges`, `solutiongroup`), model name files (`packages`), `gwt-ssm`/`gwe-ssm` (`fileinput`), `gwf-lak` (`tables`), and `gwf-sfr` (`crosssections`, `period`).

#### Composites

##### `array`

Homogeneous scalar array.

- `dtype`: `"keyword" | "integer" | "double" | "string" | "cellid"`. Required.
- `shape`: `[string]` (default `[]`). Dimension expressions listed fastest-varying first (e.g., `["ncol", "nrow", "nlay"]`). Empty means a 1D self-sizing array.
- `time_series`: `bool` (default `false`). Accepts a `utl-tas` time-array series name.
- `layered`: `bool` (default `false`). Accepts the MF6 `LAYERED` keyword.
- `index`: `bool | "signed"` (default `false`). Valid when `dtype = "integer"`.
- `fk`: `ForeignKey | null` (default `null`). Strictly local `block.field` reference for integer or string arrays.
- `model`, `allow_zero`: valid when `dtype = "cellid"`, applying to each element.

An inline array inside a record whose length varies per row (self-sizing, sized by a sibling field, or sized by a local row-level lookup) must be the rightmost field of the record.

##### `record`

Single-line product type (except when a dynamic keyword precedes a `READARRAY`-format array).

- `fields`: `{string: Scalar | Array | Record | Union}`. Required.

##### `union`

Sum type. Cannot nest another union as an arm.

- `arms`: `{string: Scalar | Array | Record}`. Required. Tagged when every arm is tagged; untagged unions try arms in declaration order.

##### `list`

1D collection of records or unions (cannot contain another list).

- `item`: `Record | Union`. Required.
- `shape`: `[string]` (default `[]`). Empty for unconstrained length, or a single exact or bounded dimension expression (e.g., `["<=maxbound"]`).

### Dimensions

#### `dims`

`Component.dims` maps dimension names to `InputDim` entries (`value`, `scope`).

- `value`: `string`. Expression over input fields or other visible dims:
  - an input scalar name (e.g., `"nlay"`, `"maxbound"`);
  - `len(field)` for the length of a self-sizing array (e.g., `"len(auxiliary)"`);
  - arithmetic over dims (`"ncol * nrow"`, `"nseg - 1"`, `"nodes - 1"`);
  - `sum(block.column)` summing an integer column in a local list (e.g., `"sum(packagedata.ncon)"`).
- `scope`: `"component" | "model" | "simulation"` (default `"component"`). Controls which other components can see the dimension:
  - `"component"`: visible only within this component and subpackages that explicitly name it in `parent`.
  - `"model"`: visible to any component attached to the same model type (used for discretization grid dims such as `nlay`, `nrow`, `ncol`, `ncpl`, `nodes`).
  - `"simulation"`: visible to all components (used for `sim-tdis` `nper`).

Runtime-only dimensions (known only after MF6 allocates internal structures) belong in `formats/mf6_memory/` `runtime_dims`, never in `formats/mf6_files/` `dims`.

#### Local row-level column lookups

An inline array in a list item may size itself from a column of another list in the same component using `block.column(fk_field)`. For example, `gwf-sfr`'s `connectiondata.ic` has `shape = ["packagedata.ncon(ifno)"]`: follow `ifno`'s local `fk` to the matching `packagedata` row and read its `ncon` column. Cross-component row lookups are not allowed in `formats/mf6_files/`.

#### Bounds

A shape element may be prefixed with `<`, `<=`, `>`, or `>=` (e.g., `"<=maxbound"`). Unprefixed shape expressions are exact. Evaluate shape expressions with `dim_value`, invert single-input expressions with `dim_input`, and split inequality prefixes with `split_bound` (all exported from `modflow_devtools.spec.formats.mf6_files`).

### Local primary and foreign keys

`formats/mf6_files/` keeps only **local** primary and foreign keys within a single component file:

- `pk`: `true` or `{scope = "<column>"}` on an `integer` or `string` column of a list item. At most one `pk` per list item. A scoped `pk` is unique within the sibling column `scope` (e.g., `(ifno, idv)` in `gwf-sfr` diversions).
- `fk`: one of:
  - local path `"block.field"` (or `{path = "block.field", scope = "<column>"}`) targeting a local `pk` column or local string array (such as `"options.auxiliary"`);
  - local bound `"<=dim"` on an `integer` column with `index = true`, targeting 1-based row positions `1..dim` (such as `iexg` in exchange observations referencing `<=nexg`).

All cross-component foreign keys, role-based keys (`mover_provider`, `mover_receiver`, `bound`), and simulation-graph rules live in `logical/roles.toml` and `logical/constraints.dl`.

### JSON Schema and block rendering

`modflow_devtools/spec/formats/mf6_files/schema.json` provides the Draft 2020-12 JSON Schema for validating individual input-file component specs (generated by `component_json_schema()`).

`Block.render()` and `Component.render()` format `BEGIN`/`END` input templates identical to MODFLOW 6 user-guide templates, supporting `developmode=False` (default) and `developmode=True`.

## Runtime memory format

`modflow_devtools/spec/formats/mf6_memory/` specifies variables exposed through the MODFLOW 6 Memory Manager and BMI. Storing runtime memory metadata separately from `formats/mf6_files/` allows API metadata to evolve without modifying input-file specs.

### Component memory specs

Each component with runtime memory metadata is stored as a standalone `MemoryComponentSpec` file (`<component>.toml`) with attributes:

- `schema_version`: `string` (`CURRENT_MEMORY_SPEC_VERSION`).
- `component`: `string`. Name of the corresponding input-file component (e.g., `"gwf-npf"`).
- `runtime_dims`: `{string: RuntimeDim}` (default `{}`). Dimensions established only at runtime.
- `variables`: `{string: MemoryScalar | MemoryArray}` (default `{}`). Memory-managed variables keyed by lower-case variable name.

`Mf6MemorySpecs` holds a collection of `MemoryComponentSpec` objects and provides helper queries for API consumers, including `runtime_dims_for(component, file_specs)`, `all_dims_for(component, file_specs)`, `settable_variables(component)`, and `encoded_variables(component)`. Its JSON Schema is shipped at `modflow_devtools/spec/formats/mf6_memory/schema.json`.

### Runtime dimensions

Each entry in `runtime_dims` declares a dimension established when MODFLOW 6 runs (never usable in input-file shapes):

- `set_in`: `"ar" | "mc" | "rp" | "ad" | "fc" | "ca" | "cq"`. Required. Simulation hook where the dimension is first established.
- `scope`: `"component" | "model" | "simulation"` (default `"component"`). Visibility to other components' memory shapes.

### Memory variable attributes

A memory variable is either a `MemoryScalar` (`type` in `"integer" | "double" | "string" | "logical"`) or a `MemoryArray` (`type = "array"`, `dtype`, `shape`). Both share:

- `set_in`: `Hook | [Hook] | null` (default `null`). Framework hook(s) where MODFLOW 6 overwrites the variable:
  - `"ar"` (Allocate and Read): set once during initialization.
  - `"mc"` (Map Connections): set once during solution initialization.
  - `"rp"` (Read and Prepare): overwritten at the start of each stress period.
  - `"ad"` (Advance): overwritten at the start of each time step.
  - `"fc"` (Formulate): assembled every solver iteration; must have `readonly = true`.
  - `"ca"` (Calculate): updated during the linear solve.
  - `"cq"` (Calculate Flows): computed after convergence; must have `readonly = true`.
- `readonly`: `bool` (default `false`). Whether API writes are disallowed.
- `settable`: `bool | null` (default `null`). Explicit API mutability distinction separating writable physical parameters (`settable = true`) from directives, layout flags, structural dimensions, and IDM staging arrays where `readonly = false` is otherwise ambiguous. A `readonly = true` variable cannot have `settable = true`.
- `logical_source`: `string | [string] | null` (default `null`). Logical attribute or list of logical columns that this variable represents (e.g., `["stage", "cond", "rbot"]` for `gwf-riv`'s `bound`, `"k22"` for `gwf-npf`'s `k22`).
- `file_source`: `string | [string] | null` (default `null`). Input-file field(s) from which the variable is loaded, when loaded directly from input.
- `encoding_flags`: `[string] | null` (default `null`). Active layout or mixed options from `logical/options.toml` that alter the units or interpretation of the stored memory values (for example, `["k22overk"]` on `gwf-npf` `k22`, `["storagecoefficient"]` on `gwf-sto` `ss`, `["length_conversion", "time_conversion"]` on `chf-dfw` `manningsn`).
- `description`: `string | null` (default `null`). API usage notes.
- `output`: `bool | null` (default `null`). Registers the variable in BMI `get_output_var_names()`.
- `budget`: `string | null` (default `null`). Budget file term name (e.g., `"WEL"`, `"FLOW-JA-FACE"`).
- `obs_type`: `string | null` (default `null`). Corresponding `utl-obs` observation type name (e.g., `"HEAD"`, `"WEL"`).

### Memory catalog validation

`validate_memory(memory_specs, file_specs, logical)` and `check_memory_strict(memory_specs, file_specs, logical)` verify that:

- Every memory spec names a valid component in `formats/mf6_files/`.
- Every memory array shape references a dimension visible in input-file `dims` or memory `runtime_dims`.
- Every `file_source` names a real input-file field on the component.
- Every `encoding_flags` entry exists on the component and has label `layout` or `mixed` in `logical/options.toml`.
- Mutability invariants hold (`fc`/`cq` hooks require `readonly = true`; `readonly = true` forbids `settable = true`).

## NetCDF profile

`formats/mf6_netcdf/` (reserved) describes the mapping between logical datasets and CF/UGRID NetCDF archives (both grouped archives and MF6's ungrouped flat NetCDF input/output format). Input-file fields mark NetCDF eligibility with `netcdf = true`, and `logical/options.toml` distinguishes logical attributes from layout and directive encoding metadata.

## Appendix: Design rationale and formal foundations

Separating the logical specification from format specifications rests on three standard ideas chosen to match the actual shape of MODFLOW 6 rather than forcing every concern into one per-file schema.

### Why a graph schema (ACSet) for the logical spec and IDLs for formats

An **Interface Definition Language (IDL)** (such as Protocol Buffers or Kaitai Struct) describes the exact local wire layout of one file or API payload at a time: block names, keywords, token order, 1-based indices, and inline array shapes. That matches MODFLOW 6's input files and runtime memory buffers closely, which is why `formats/mf6_files/` and `formats/mf6_memory/` remain lean per-component IDLs.

A MODFLOW 6 simulation as a whole, however, is not a tree of independent files. It is a small, fixed-depth **typed directed graph** (in categorical data modeling, an **Attributed C-Set** or **ACSet**, equivalent to a normalized relational schema): entities (`Simulation`, `Model`, `Exchange`, `Solution`, `Package`, `Spc`, `Table`) connected by typed foreign-key arrows (`model1`, `model2`, `flow_package`, `models`) and scalar attributes. Putting graph relationships in `logical/` lets every consumer navigate edges in any direction without copying parameters down the file-inclusion tree.

### Why parent-hosted fields (`hosts`) replace parameter passing

Earlier DFN prototypes modeled split-file attributes (such as `Exchange.(model1, model2)` written in `sim-nam` or `Spc.flow_package` written in `ssm`) as top-down inherited parameters (`params` and `File.args`), effectively turning the file schema into an attribute grammar. Because a MODFLOW 6 simulation is a shallow graph rather than a recursive syntax tree, parameter passing required copy rules through intermediate files (forwarding `model1`/`model2` through exchanges to `gwf-gnc` and `gwf-mvr`) while still missing reverse-graph lookups like `flow_model`.

`formats/mf6_files/` replaces `params`, `File.args`, and cross-component `ForeignKey` rules with a single serialization annotation: `File.hosts`, which states which logical attributes of a child entity are stored on its parent's binding row. Across all MODFLOW 6 components, the only cross-file facts needed at parse time are scoped dimensions (`nlay`, `nrow`, `ncol`, `ncpl`, `nodes`, `nper`), `ncelldim` for `cellid`s (`"model1"` / `"model2"` on the six two-model components), and the owning component's `[observations]` forms for `utl-obs`.

### Why stratified Datalog for relational constraints

Cross-component validation in MODFLOW 6 is relational: joining models, exchanges, solutions, packages, options, roles, and observations, plus one graph-reachability check (SFR reach acyclicity). Writing those checks directly in SQL repeats schema boilerplate and fails silently on column or join typos; writing them as ad hoc Python graph walkers scatters the specification across client code. A stratified Datalog subset with linear recursion is concise, guaranteed to terminate, statically type-checked against the logical and input-file schemas, and compiles directly to standard SQLite views without requiring an external Datalog runtime.

### Partial lenses for multi-variant packages

Variants such as `gwf-rch` / `gwf-rcha` and `gwf-wel` / `gwf-welg` are different file encodings of the same logical concept. Mapping from the canonical list form to an array form is a **partial lens**: it succeeds only when explicit preconditions hold (for example, at most one recharge entry per cell column per stress period, no `BOUNDNAMES`, and a layered DIS/DISV grid for `gwf-rcha`). Recording those conditions in `logical/concepts/*.toml` keeps conversion tools, validators, and documentation aligned on a single source of truth.
