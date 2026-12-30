# MODFLOW 6 specification

This document describes the MODFLOW 6 specification in `modflow_devtools.spec`. Each component has one specification file covering its logical metadata, input-file layout, and runtime memory variables, paired with a single shared `common.toml` file for corpus-level role definitions and common option classifications.

It replaces the definition (DFN) file format described in the [MODFLOW 6 input specification language](https://modflow6.readthedocs.io/en/latest/_dev/dfn.html) guide. A DFN file lists the input variables of one component as flat attribute sets. The specification here keeps that per-component file layout (and shared `common.toml`, analogous to `common.dfn`) while nesting blocks, records, unions, and lists and adding explicit logical and runtime memory sections.

The `modflow_devtools.spec` module is experimental and may change without notice until version 2.x. To suppress the warning it emits on import:

```python
import warnings
warnings.filterwarnings("ignore", message=".*modflow_devtools.spec.*experimental.*")
```

- [Overview](#overview)
  - [Layout and consumers](#layout-and-consumers)
  - [Loading and versioning](#loading-and-versioning)
- [Shared specification (`common.toml`)](#shared-specification-commontoml)
  - [Roles](#roles)
  - [Common options](#common-options)
- [Components](#components)
  - [Shared attributes](#shared-attributes)
  - [Component types](#component-types)
  - [Role implementations](#role-implementations)
  - [Cross-component rules](#cross-component-rules)
- [Input-file blocks and fields](#input-file-blocks-and-fields)
  - [Blocks](#blocks)
  - [Fields](#fields)
  - [Option classification](#option-classification)
  - [Dimensions](#dimensions)
  - [Local primary and foreign keys](#local-primary-and-foreign-keys)
  - [JSON Schema and block rendering](#json-schema-and-block-rendering)
- [Runtime memory](#runtime-memory)
  - [Runtime dimensions](#runtime-dimensions)
  - [Memory variable attributes](#memory-variable-attributes)
- [Validation](#validation)
- [Appendix: Design rationale](#appendix-design-rationale)

## Overview

A MODFLOW 6 simulation consists of interacting components: a root simulation, a temporal discretization (TDIS), hydrologic process models, model-to-model exchanges, numerical solutions, packages, and utility files. A single logical concept can have multiple input representations. For example, areal recharge can be written as a list-based package (`gwf-rch`) or a layer-array package (`gwf-rcha`), and a single entity's attributes can be split across files, as when `sim-nam` records an exchange's two endpoint models outside the exchange file.

### Layout and consumers

A specification directory contains one shared `common.toml` file and one `<component>.toml` (or `.json`) file per component:

```text
<spec_dir>/
├── common.toml        # Corpus-level role definitions and common option classifications
├── sim-nam.toml       # Root simulation component
├── gwf-nam.toml       # Model component (logical model metadata + blocks + memory)
├── gwf-riv.toml       # Package component (roles + blocks + observations + memory)
└── ...
```

The `modflow_devtools.spec` package provides the Python schema, validator, legacy DFN converter, and registries:

```text
modflow_devtools/spec/
├── common.toml        # Bundled shared roles and common options
├── schema.py          # Unified component, common, and Spec models
├── memory.py          # Runtime memory variable and RuntimeDim models
├── validate.py        # Cross-scope static validation
├── convert.py         # Legacy DFN bridge
├── registry.py        # Local and remote spec registries
├── schema.json        # Draft 2020-12 JSON Schema for component files
└── common.schema.json # Draft 2020-12 JSON Schema for common.toml
```

Each downstream consumer reads the sections it needs from the same component files:

- **MODFLOW 6 (`mf6ivar`, IDM)** reads component `dims`, `blocks`, and `observations` to generate Fortran IDM tables and input-guide templates.
- **`modflowapi` and BMI/XMI clients** read `runtime_dims`, `memory`, and option classifications to determine whether a runtime variable is safe to write, when MF6 overwrites it, what logical quantity it represents, and whether an active layout option changes its interpretation.
- **FloPy 4 and standalone validators** read component metadata (`dependent_variable`, `solution`, `discretizations`, `variant`, `roles`), option classifications, and input blocks for code generation, parsing, writing, xarray encoding separation, layout conversions (`RCH` / `RCHA`, `WEL` / `WELG`), and cross-component checks.

### Loading and versioning

Load a specification directory directly with `Spec.load(path)`, or through `LocalSpecRegistry(path)` and `RemoteSpecRegistry(release_id)` (`registry.spec()`, `registry.common()`). Both registries read native specification directories directly and convert legacy `dfns` corpora on load. Load the bundled `common.toml` directly with `modflow_devtools.spec.load_common()`.

The specification has one Semantic Versioning `schema_version` (`CURRENT_SPEC_VERSION`), starting at `0.1.0` and promoting to `1.0.0` when stable. It is independent of the `modflow-devtools` package version. All component files and `common.toml` in a loaded `Spec` must agree on `schema_version`.

## Shared specification (`common.toml`)

`common.toml` holds the small set of metadata that applies across the whole corpus rather than to a single component: cross-component role definitions and shared option classifications.

### Roles

`[roles.<name>]` in `common.toml` defines cross-component interfaces (roles) used when a reference target can be one of several component types:

- `key_kind`: `"index" | "pk" | "ncpl_align"`. What kind of key the role exposes.
- `gate_option`: `string | null` (default `null`). Option that must be enabled on a component for it to participate in the role (e.g., `"mover"` for mover roles).
- `description`: `string | null` (default `null`).

The four roles in MODFLOW 6 are:

| Role | `key_kind` | `gate_option` | Purpose |
|---|---|---|---|
| `mover_provider` | `index` | `mover` | Packages supplying water, mass, or energy to `gwf-mvr`. |
| `mover_receiver` | `index` | `mover` | Advanced packages receiving diverted water, mass, or energy from `gwf-mvr`. |
| `bound` | `index` | none | Packages exposing 1-based boundary indices referenced by list-based `utl-spc`. |
| `layer_array_bound` | `ncpl_align` | none | Layer-array packages (`gwf-rcha`, `gwf-evta`) paired with array-based `utl-spca`. |

Observation dispatch is derived directly from `[observations]` tables on each component rather than duplicated as a role.

### Common options

`[options.<name>]` in `common.toml` classifies options shared across many components (such as `save_flows`, `print_input`, `auxiliary`, `boundnames`, `obs_filerecord`, `ts_filerecord`, `mover`, discretization georeferencing options, and variant switches `readasarrays`/`readarraygrid`). Each entry declares `label`, `affects_values`, and optional `notes` (see [Option classification](#option-classification)).

## Components

A component file defines a `"simulation"`, `"model"`, or `"package"`.

### Shared attributes

- `type`: `"simulation" | "model" | "package"`. Required.
- `schema_version`: `string | null` (default `CURRENT_SPEC_VERSION`). Specification version.
- `name`: `string`. Required. Hyphenated stem (e.g., `"sim-nam"`, `"gwf-chd"`).
- `parent`: `null | "*" | string | [string]` (default `null`). Valid parent components: `null` for root only (`simulation`), `"*"` for any parent, or a selector string/list naming component types (`"simulation"`, `"model"`, `"package"`), subtypes (`"solution"`, `"exchange"`, `"stress"`, `"advanced"`, `"utility"`), or concrete component names (e.g., `"gwf-nam"`).
- `ftype`: `string | null` (default `null`). File-type token in name files and file records (e.g., `"GWF6"`, `"DIS6"`, `"RCH6"`, `"GWF6-GWF6"`). Variants share their base component's token (`gwf-rch` and `gwf-rcha` both use `"RCH6"`). `null` only for `sim-nam`.
- `developmode`: `bool` (default `false`). Marks unreleased components allowed only in develop-mode builds. If a model sets `developmode = true`, its exchanges and exclusive packages must also set it.
- `dims`: `{string: InputDim} | null` (default `null`). Named parse-time dimensions resolvable from input fields. See [Dimensions](#dimensions).
- `runtime_dims`: `{string: RuntimeDim} | null` (default `null`). Dimensions established only at runtime. See [Runtime dimensions](#runtime-dimensions).
- `roles`: `{string: RoleImplementation} | null` (default `null`). Cross-component roles implemented by this component. See [Role implementations](#role-implementations).
- `blocks`: `{string: Block} | null` (default `null`). Input blocks in file order.
- `observations`: `{string: ObservationField} | null` (default `null`). Observation types accepted in an attached `utl-obs` file, keyed by lower-case observation type name. Each entry is an untagged field describing the ID (and optional ID2) tokens following the observation type.
- `memory`: `{string: MemoryVariable} | null` (default `null`). Memory-managed runtime variables keyed by lower-case variable name. See [Runtime memory](#runtime-memory).

### Component types

- **Simulation** (`type = "simulation"`): root of the file hierarchy (`parent = null`).
- **Model** (`type = "model"`): hydrologic process model name file (e.g., `gwf-nam`, `gwt-nam`). Adds logical model-type metadata:
  - `dependent_variable`: `string | null` (default `null`). Computed state variable name (e.g., `"head"` for `gwf-nam`, `"concentration"` for `gwt-nam`, `"temperature"` for `gwe-nam`, `"stage"` for `chf-nam` and `olf-nam`, `null` for `prt-nam`).
  - `solution`: `"sln-ims" | "sln-ems" | null` (default `null`). Required numerical solution type.
  - `discretizations`: `[string]` (default `[]`). Valid discretization package components for the model type (e.g., `["gwf-dis", "gwf-disv", "gwf-disu"]`).
- **Package** (`type = "package"`): any other input component. Adds:
  - `multi`: `bool` (default `false`). Whether multiple instances may attach to the same parent.
  - `subtype`: `"solution" | "exchange" | "stress" | "advanced" | "utility" | null` (default `null`). Functional grouping used by `parent` selectors, `File.component` selectors, and code generation.
  - `variant`: `Variant | null` (default `null`). Present on alternate-encoding packages (`gwf-rcha`, `gwf-welg`, `utl-spca`, etc.) to link back to their canonical base component:
    - `base`: `string`. Canonical list-based component sharing the same logical fields (e.g., `"gwf-rch"` for `gwf-rcha`).
    - `option`: `string`. Layout or mixed option selecting the alternate encoding (`"readasarrays"` or `"readarraygrid"`).

Consumers query component relations on `Spec` via `spec.models`, `spec.variants`, `spec.option(component, option)`, `spec.base_component(component)`, `spec.variant_family(component)`, `spec.roles_for(component)`, and `spec.implementations_of(role)`.

### Role implementations

Each component declares the roles it implements in `[roles]`, keyed by a role name defined in `common.toml`. Each `RoleImplementation` is written as a shorthand string or an inline table with exactly one source key (`path`, `bound`, or `kind`) and an optional `when` option override (needed only when overriding the role's `gate_option` from `common.toml`):

- `"block.field"` or `{path = "block.field"}`: a local primary-key column (e.g., `"packagedata.ifno"`, `"outlets.outletno"`).
- `"<=dim"` or `{bound = "dim"}`: 1-based positional indices from `1` to `dim` (e.g., `"<=maxbound"`, `"<=nlakeconn"`, `"<=ngwfnodes"`).
- `"ncpl"` or `{kind = "ncpl"}`: cell-column alignment for layer-array packages (`gwf-rcha`, `gwf-evta`).

```toml
[roles]
bound = "<=maxbound"
mover_provider = "<=maxbound"
```

### Cross-component rules

MODFLOW 6 has rules that involve more than one component: an exchange's models must exist and have the right types, a mover's providers and receivers must be packages with `MOVER` set, SSM must name packages of the flow model, and an observation must use a type and ID form its target supports. The specification does not state these rules. Each consumer checks the ones it needs against its own representation of a simulation, and MODFLOW 6 checks them all when it reads the input.

The specification supplies the data such checks read: the solution and discretization types on each model, the roles each component implements (`[roles]` and `common.toml`), local `pk` and `fk` columns, `File.hosts`, and `[observations]` forms.

## Input-file blocks and fields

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
- `empty_clears`: `bool` (default `false`). Whether an explicit empty block (`BEGIN PERIOD k` / `END PERIOD`) clears active state: `true` for `"replace"` blocks and `READARRAYGRID` (`"per_array"`) packages; `false` for `"none"`, `"per_setting"`, and `READASARRAYS` (`"per_array"`) packages.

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
- `label`, `affects_values`, `notes`: option classification attributes allowed only on top-level fields of the `options` block. See [Option classification](#option-classification).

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

- `model`: `"model1" | "model2" | null` (default `null`). Which model's grid determines `ncelldim`: `null` for the component's own model, `"model1"` or `"model2"` for exchanges and `gwf-gnc`.
- `allow_zero`: `bool` (default `false`). Allows all-zero cellids to mean "no cell" (`gwf-sfr` `packagedata.cellid`, `gwf-gnc` `cellidsj`).

##### `file`

Path to an external input or output file. Leading keywords (such as `OBS6` or `TAB6`) are sibling `keyword` fields in an enclosing `record`.

- `direction`: `"in" | "out"`. Required.
- `mode_keyword`: `bool` (default `true`). Whether `FILEIN` or `FILEOUT` precedes the path.
- `component`: `string | [string] | null` (default `null`). Target component selector for input files (`direction = "in"`).
- `component_ftype`: `string | null` (default `null`). Sibling `string` field naming the target component's `ftype` token (e.g., `mtype`, `exgtype`, `ftype`).
- `hosts`: `{string: string} | null` (default `null`). Maps attribute names of the child component to sibling columns serialized on this parent binding row:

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

### Option classification

Top-level fields in a component's `options` block carry option classification metadata, either directly on the field or inherited from a variant's base component or `common.toml` (`[options.<name>]`):

- `label`: `"logical" | "layout" | "directive" | "mixed"`.
  - `logical`: changes the physical or mathematical problem solved by MODFLOW 6 (e.g., `newton`, `perched`, `mover`, `surf_rate_specified`).
  - `layout`: changes only how input data is encoded or stored, without changing the underlying model (e.g., `readasarrays`, `readarraygrid`, `k22overk`, `storagecoefficient`, `modelnames`, `local_xy`).
  - `directive`: controls output, diagnostics, or runtime I/O behavior without changing the physical solution (e.g., `print_input`, `save_flows`, `obs_filerecord`, `nogrb`).
  - `mixed`: changes both data encoding and numerical formulation (`head_based` in `gwf-csub`).
- `affects_values`: `bool` (default `false`). Whether the option changes what stored values of other fields mean, as `k22overk` does for `k22` and `storagecoefficient` does for `ss`.
- `notes`: `string | null` (default `null`). Optional rationale notes.

Resolution via `spec.option(component, option)` checks the component's own `options` block field first, then the base component's `options` block field for variants, and finally `common.toml`. Component files omit `label` when inheriting identically from `common.toml` or their base component.

```toml
[blocks.options.fields.k22overk]
type = "keyword"
longname = "keyword to indicate K22 is ratio of K"
optional = true
label = "layout"
affects_values = true
```

Tools use these classifications to separate logical model data from layout and directive encoding metadata (for example, placing `logical`/`mixed` options in xarray `Dataset.attrs` and `layout`/`directive` options in `Dataset.encoding`, or ignoring `directive` options when comparing models). A comparison of two models must decode the values that an `affects_values` option changes, or compare the option too.

### Dimensions

#### `dims`

`Component.dims` maps parse-time dimension names to `InputDim` entries (`value`, `scope`):

- `value`: `string`. Expression over input fields or other visible dims:
  - an input scalar name (e.g., `"nlay"`, `"maxbound"`);
  - `len(field)` for the length of a self-sizing array (e.g., `"len(auxiliary)"`);
  - arithmetic over dims (`"ncol * nrow"`, `"nseg - 1"`, `"nodes - 1"`);
  - `sum(block.column)` summing an integer column in a local list (e.g., `"sum(packagedata.ncon)"`).
- `scope`: `"component" | "model" | "simulation"` (default `"component"`). Controls visibility:
  - `"component"`: visible only within this component and subpackages that explicitly name it in `parent`.
  - `"model"`: visible to any component attached to the same model type (used for discretization grid dims such as `nlay`, `nrow`, `ncol`, `ncpl`, `nodes`).
  - `"simulation"`: visible to all components (used for `sim-tdis` `nper`).

Runtime-only dimensions belong in `runtime_dims`, never in `dims`.

#### Local row-level column lookups

An inline array in a list item may size itself from a column of another list in the same component using `block.column(fk_field)`. For example, `gwf-sfr`'s `connectiondata.ic` has `shape = ["packagedata.ncon(ifno)"]`: follow `ifno`'s local `fk` to the matching `packagedata` row and read its `ncon` column. Cross-component row lookups are not allowed.

#### Bounds

A shape element may be prefixed with `<`, `<=`, `>`, or `>=` (e.g., `"<=maxbound"`). Unprefixed shape expressions are exact. Evaluate shape expressions with `dim_value`, invert single-input expressions with `dim_input`, and split inequality prefixes with `split_bound` (exported from `modflow_devtools.spec`).

### Local primary and foreign keys

Input fields keep only **local** primary and foreign keys within a single component file:

- `pk`: `true` or `{scope = "<column>"}` on an `integer` or `string` column of a list item. At most one `pk` per list item. A scoped `pk` is unique within the sibling column `scope` (e.g., `(ifno, idv)` in `gwf-sfr` diversions).
- `fk`: one of:
  - local path `"block.field"` (or `{path = "block.field", scope = "<column>"}`) targeting a local `pk` column or local string array (such as `"options.auxiliary"`);
  - local bound `"<=dim"` on an `integer` column with `index = true`, targeting 1-based row positions `1..dim` (such as `iexg` in exchange observations referencing `<=nexg`).

References to other components are not encoded as field `fk`s; `[roles]` records role-based keys (`mover_provider`, `mover_receiver`, `bound`, `layer_array_bound`), and each consumer checks the references (see [Cross-component rules](#cross-component-rules)).

### JSON Schema and block rendering

`modflow_devtools/spec/schema.json` provides the Draft 2020-12 JSON Schema for validating individual component files (`component_json_schema()`), and `modflow_devtools/spec/common.schema.json` provides the schema for `common.toml` (`common_json_schema()`).

`Block.render()` and `Component.render()` format `BEGIN`/`END` input templates identical to MODFLOW 6 user-guide templates, supporting `developmode=False` (default) and `developmode=True`.

## Runtime memory

A component's `[runtime_dims]` and `[memory]` tables specify variables exposed through the MODFLOW 6 Memory Manager and BMI. `Spec` provides helper queries for API consumers, including `spec.runtime_dims_for(component)`, `spec.all_dims_for(component)`, `spec.settable_variables(component)`, and `spec.encoded_variables(component)`.

### Runtime dimensions

Each entry in `[runtime_dims.<name>]` declares a dimension established when MODFLOW 6 runs (never usable in input-file shapes):

- `set_in`: `"ar" | "mc" | "rp" | "ad" | "fc" | "ca" | "cq"`. Required. Simulation hook where the dimension is first established.
- `scope`: `"component" | "model" | "simulation"` (default `"component"`). Visibility to other components' memory shapes.

### Memory variable attributes

Each entry in `[memory.<name>]` is either a `MemoryScalar` (`type` in `"integer" | "double" | "string" | "logical"`) or a `MemoryArray` (`type = "array"`, `dtype`, `shape`). Both share:

- `set_in`: `Hook | [Hook] | null` (default `null`). Framework hook(s) where MODFLOW 6 overwrites the variable:
  - `"ar"` (Allocate and Read): set once during initialization.
  - `"mc"` (Map Connections): set once during solution initialization.
  - `"rp"` (Read and Prepare): overwritten at the start of each stress period.
  - `"ad"` (Advance): overwritten at the start of each time step.
  - `"fc"` (Formulate): assembled every solver iteration; cannot have `settable = true`.
  - `"ca"` (Calculate): updated during the linear solve.
  - `"cq"` (Calculate Flows): computed after convergence; cannot have `settable = true`.
- `settable`: `bool` (default `false`). Whether the variable is a writable physical or numerical parameter safe to modify via BMI/API (as opposed to read-only state, directives, layout flags, structural dimensions, or IDM staging buffers).
- `logical_source`: `string | [string] | null` (default `null`). Logical attribute or list of logical columns that this variable represents (e.g., `["stage", "cond", "rbot"]` for `gwf-riv`'s `bound`, `"k22"` for `gwf-npf`'s `k22`).
- `file_source`: `string | [string] | null` (default `null`). Input-file field(s) from which the variable is loaded, when loaded directly from input.
- `encoding_flags`: `[string] | null` (default `null`). Active layout or mixed options that alter the units or interpretation of the stored memory values (for example, `["k22overk"]` on `gwf-npf` `k22`, `["storagecoefficient"]` on `gwf-sto` `ss`, `["length_conversion", "time_conversion"]` on `chf-dfw` `manningsn`).
- `description`: `string | null` (default `null`). API usage notes.
- `output`: `bool | null` (default `null`). Registers the variable in BMI `get_output_var_names()`.
- `budget`: `string | null` (default `null`). Budget file term name (e.g., `"WEL"`, `"FLOW-JA-FACE"`).
- `obs_type`: `string | null` (default `null`). Corresponding `utl-obs` observation type name (e.g., `"HEAD"`, `"WEL"`).

## Validation

`validate(spec)` and `check_strict(spec)` verify structural consistency across all scopes of a `Spec`:

- Every option field across all components resolves to a classification (locally, via its variant base, or in `common.toml`), without redundant duplicates of inherited classifications.
- Option classification attributes (`label`, `affects_values`, `notes`) appear only on top-level fields of the `options` block.
- Every model's `solution` and `discretizations` exist in the spec.
- Every package `variant` references an existing non-variant base component and a `layout` or `mixed` option accepted by the variant component.
- Every `[roles]` entry names a role defined in `common.toml`, resolves to a valid local `block.field` primary key or visible dimension, and has a valid gate option on that component.
- Every memory array shape references a dimension visible in input `dims` or `runtime_dims`.
- Every memory `file_source` names an input field on the component, and every `logical_source` resolves on the component, its variant family, or its model's dependent variable.
- Every memory `encoding_flags` entry exists on the component with label `layout` or `mixed`.
- Mutability invariants hold (`fc`/`cq` hooks forbid `settable = true`, and variables backed by `directive` or `layout` options cannot be `settable = true`).

## Appendix: Design rationale

### One file per component plus `common.toml`

MODFLOW 6 owns and releases all three scopes (logical metadata, input-file layout, and runtime memory) together. Nearly all metadata in all three scopes is per-component and cross-references fields, dimensions, and options of the same component. Keeping them as distinct sections inside `<component>.toml`, with only corpus-level role definitions and common option defaults in `common.toml`, keeps edits to a package in one file while preserving clean conceptual boundaries between input syntax, logical classification, and runtime memory.

### Why parent-hosted fields (`hosts`) replace parameter passing

Earlier DFN prototypes modeled split-file attributes (such as `Exchange.(model1, model2)` written in `sim-nam` or `Spc.flow_package` written in `ssm`) as top-down inherited parameters (`params` and `File.args`), effectively turning the file schema into an attribute grammar. Because a MODFLOW 6 simulation is a shallow graph rather than a recursive syntax tree, parameter passing required copy rules through intermediate files (forwarding `model1`/`model2` through exchanges to `gwf-gnc` and `gwf-mvr`) while still missing reverse-graph lookups like `flow_model`.

`File.hosts` replaces `params`, `File.args`, and cross-component `ForeignKey` rules with a single serialization annotation stating which logical attributes of a child entity are stored on its parent's binding row. Across all MODFLOW 6 components, the only cross-file facts needed at parse time are scoped dimensions (`nlay`, `nrow`, `ncol`, `ncpl`, `nodes`, `nper`), `ncelldim` for `cellid`s (`"model1"` / `"model2"` on the six two-model components), and the owning component's `[observations]` forms for `utl-obs`.

### Why cross-component rules are left to consumers

Cross-component validation in MODFLOW 6 is relational: it joins models, exchanges, solutions, packages, options, roles, and observations, and has one graph-reachability check (SFR reach acyclicity). A shared, executable statement of the rules, in SQL or a rule language, needs every consumer to first copy its simulation into the rule engine's tables. That copying is most of the work and is specific to each consumer, while the rules themselves are short in any language once the simulation is at hand. The specification therefore shares the data the rules depend on and leaves the checks to each consumer.

### Partial lenses for multi-variant packages

Variants such as `gwf-rch` / `gwf-rcha` and `gwf-wel` / `gwf-welg` are different file encodings of the same logical package. Mapping from the canonical list form to an array form is a **partial lens**: it succeeds only when preconditions hold (for example, at most one recharge entry per cell column per stress period, no `BOUNDNAMES`, and a layered DIS/DISV grid for `gwf-rcha`). Recording `variant = { base = ..., option = ... }` on the eight variant packages lets memory validators and conversion tools resolve shared logical fields without duplicating component schemas.
