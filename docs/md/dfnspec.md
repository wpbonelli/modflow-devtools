# MODFLOW 6 specification

This is the MODFLOW 6 specification in `modflow_devtools.spec`. There is one file per component. The file says what the component is, what its input file looks like, and what it keeps in memory.

It replaces the definition (DFN) file format described in the [MODFLOW 6 input specification language](https://modflow6.readthedocs.io/en/latest/_dev/dfn.html) guide. A DFN file lists a component's input variables as flat attribute sets and leaves the structure to the reader. Here the blocks, records, unions and lists are nested as they appear in the input file, and the logical and runtime memory information is written down next to them.

The module is experimental. It can change without notice until version 2.x, and it warns on import. To silence the warning:

```python
import warnings
warnings.filterwarnings("ignore", message=".*modflow_devtools.spec.*experimental.*")
```

- [Overview](#overview)
  - [Layout and consumers](#layout-and-consumers)
  - [Loading and versioning](#loading-and-versioning)
- [Components](#components)
  - [Shared attributes](#shared-attributes)
  - [Component types](#component-types)
  - [Roles](#roles)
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

A MODFLOW 6 simulation is a set of components: a root simulation, a temporal discretization (TDIS), hydrologic process models, exchanges between models, numerical solutions, packages, and utility files.

The input does not map one-to-one onto the concepts. Areal recharge can be written as a list-based package (`gwf-rch`) or a layer-array package (`gwf-rcha`). An exchange's two models are named in `sim-nam`, not in the exchange file. The specification has to say so in both cases.

### Layout and consumers

A specification directory holds one `<component>.toml` (or `.json`) file per component and nothing else:

```text
<spec_dir>/
├── sim-nam.toml       # Root simulation
├── gwf-nam.toml       # Model: model metadata, blocks, memory
├── gwf-riv.toml       # Package: roles, blocks, observations, memory
└── ...
```

The Python package:

```text
modflow_devtools/spec/
├── schema.py          # Component and Spec models
├── memory.py          # Memory variable and RuntimeDim models
├── validate.py        # Checks across scopes and components
├── convert.py         # Legacy DFN converter
├── registry.py        # Local and remote registries
└── schema.json        # Draft 2020-12 JSON Schema for component files
```

Three kinds of consumer read the same files and take what they need:

- **MODFLOW 6 (`mf6ivar`, IDM)** reads `dims`, `blocks` and `observations` to generate the Fortran IDM tables and the input-guide templates.
- **`modflowapi` and BMI/XMI clients** read `runtime_dims`, `memory` and option classifications. They want to know whether a variable is safe to write, when MODFLOW 6 will overwrite it, what quantity it holds, and whether an option changes what the stored numbers mean.
- **FloPy 4 and standalone validators** read component metadata (`dependent_variable`, `solution`, `discretizations`, `variant`, `roles`), option classifications and input blocks. They use them for code generation, parsing, writing, conversion between list and array forms (`RCH` / `RCHA`, `WEL` / `WELG`), and cross-component checks.

### Loading and versioning

Load a directory with `Spec.load(path)`, or through `LocalSpecRegistry(path)` or `RemoteSpecRegistry(release_id)` and `registry.spec()`. The registries read a specification directory as it is. Given a legacy `dfns` corpus, they convert it on load.

The specification has one Semantic Versioning `schema_version` (`CURRENT_SPEC_VERSION`). It starts at `0.1.0` and becomes `1.0.0` when it is stable. It has nothing to do with the `modflow-devtools` package version. Every component file in a loaded `Spec` must carry the same one.

## Components

A component file defines a `"simulation"`, a `"model"`, or a `"package"`.

Throughout this document, an attribute not marked required defaults to `null`, `false`, or empty, according to its type. Other defaults are stated.

### Shared attributes

- `type`: `"simulation" | "model" | "package"`. Required.
- `name`: `string`. Required. Hyphenated stem, such as `"sim-nam"` or `"gwf-chd"`.
- `schema_version`: `string`. Defaults to `CURRENT_SPEC_VERSION`.
- `parent`: `null | "*" | string | [string]`. What the component may attach to. `null` means nothing, which is true only of the simulation. `"*"` means anything. Otherwise a selector or list of selectors: a component type (`"simulation"`, `"model"`, `"package"`), a subtype (`"solution"`, `"exchange"`, `"stress"`, `"advanced"`, `"utility"`), or a component name (`"gwf-nam"`).
- `ftype`: `string | null`. The file-type token used in name files and file records (`"GWF6"`, `"DIS6"`, `"RCH6"`, `"GWF6-GWF6"`). A variant uses its base component's token, so `gwf-rch` and `gwf-rcha` are both `"RCH6"`. Only `sim-nam` has none.
- `developmode`: `bool`. The component is unreleased and allowed only in develop-mode builds. If a model sets it, so must its exchanges and the packages exclusive to it.
- `dims`: `{string: InputDim}`. Dimensions that can be worked out from the input. See [Dimensions](#dimensions).
- `runtime_dims`: `{string: RuntimeDim}`. Dimensions that exist only once MODFLOW 6 is running. See [Runtime dimensions](#runtime-dimensions).
- `roles`: `{string: RoleImplementation}`. Roles the component implements. See [Roles](#roles).
- `blocks`: `{string: Block}`. Input blocks, in file order.
- `observations`: `{string: ObservationField}`. Observation types accepted in an attached `utl-obs` file, keyed by lower-case type name. Each entry is an untagged field describing the ID tokens (and ID2, if any) that follow the type.
- `memory`: `{string: MemoryVariable}`. Memory-managed variables, keyed by lower-case name. See [Runtime memory](#runtime-memory).

### Component types

- **Simulation** (`type = "simulation"`). The root. `parent = null`.
- **Model** (`type = "model"`). A model name file, such as `gwf-nam` or `gwt-nam`. Adds:
  - `dependent_variable`: `string | null`. What the model solves for: `"head"` for `gwf-nam`, `"concentration"` for `gwt-nam`, `"temperature"` for `gwe-nam`, `"stage"` for `chf-nam` and `olf-nam`. `prt-nam` has none.
  - `solution`: `"sln-ims" | "sln-ems" | null`. The numerical solution the model requires.
  - `discretizations`: `[string]`. The discretization packages the model accepts, such as `["gwf-dis", "gwf-disv", "gwf-disu"]`.
- **Package** (`type = "package"`). Everything else. Adds:
  - `multi`: `bool`. More than one instance may attach to the same parent.
  - `subtype`: `"solution" | "exchange" | "stress" | "advanced" | "utility" | null`. A grouping used by `parent` selectors, `File.component` selectors, and code generation.
  - `variant`: `Variant | null`. Set on a package that is another encoding of an existing one (`gwf-rcha`, `gwf-welg`, `utl-spca` and the like):
    - `base`: `string`. The list-based component with the same logical fields (`"gwf-rch"` for `gwf-rcha`).
    - `option`: `string`. The option that selects this encoding, `"readasarrays"` or `"readarraygrid"`.

`Spec` answers questions about these relations: `spec.models`, `spec.variants`, `spec.option(component, option)`, `spec.base_component(component)`, `spec.variant_family(component)`, `spec.roles_for(component)`, and `spec.implementations_of(role)`.

### Roles

Some references can land on any of several component types. A role names what those components have in common. There are four:

| Role | Purpose |
|---|---|
| `mover_provider` | Packages that supply water, mass, or energy to `gwf-mvr`. |
| `mover_receiver` | Advanced packages that receive it. |
| `bound` | Packages whose 1-based boundary indices are referenced by list-based `utl-spc`. |
| `layer_array_bound` | Layer-array packages (`gwf-rcha`, `gwf-evta`) paired with array-based `utl-spca`. |

A component lists its roles in `[roles]`, keyed by role name. Any other name is an error. Each entry is a `RoleImplementation`: exactly one of `path`, `bound`, or `kind`, and optionally `when`.

- `path = "block.field"`: a local primary-key column, such as `"packagedata.ifno"` or `"outlets.outletno"`.
- `bound = "dim"`: 1-based positions from `1` to `dim`, such as `maxbound`, `nlakeconn`, or `ngwfnodes`.
- `kind = "ncpl"`: alignment by cell column, for layer-array packages.
- `when`: `string | null`. An option in the component's `options` block. The component takes part in the role only when the option is set. Mover roles set `when = "mover"`.

Without `when`, an entry may be shortened to a string: `"block.field"`, `"<=dim"`, or `"ncpl"`.

```toml
[roles]
bound = "<=maxbound"
mover_provider = { bound = "maxbound", when = "mover" }
```

Observations are not a role. Which observations a component accepts is read from its `[observations]` table.

### Cross-component rules

MODFLOW 6 has rules that span components. An exchange's models must exist and be of the right types. A mover's providers and receivers must be packages with `MOVER` set. SSM must name packages of the flow model. An observation must use a type and ID form its target supports.

The specification does not state these rules. Each consumer checks the ones it cares about against its own representation of a simulation. MODFLOW 6 checks all of them when it reads the input, which is the check that counts.

What the specification does supply is the data those checks read: the solution and discretization types on each model, the roles on each component, local `pk` and `fk` columns, `File.hosts`, and the `[observations]` forms.

## Input-file blocks and fields

### Blocks

A block is a `BEGIN <name>` / `END <name>` section of an input file.

#### Attributes

- `name`: `string`. Required. The name on the `BEGIN` line.
- `fields`: `{string: InputField}`. Fields in definition order.
- `header`: `BlockHeader | null`. Set when a token follows the name on the `BEGIN` line, as in `BEGIN PERIOD <iper>`. A block with a header may repeat. A block without one may not. `Block.repeats` reports which.
- `write_if_empty`: `bool`. A writer must emit `BEGIN`/`END` even when every field is absent. Some components expect their `options` block whether or not it says anything.

A block is optional if and only if all of its fields are optional. This is not declared.

#### `header`

- `field`: `InputField`. Required. The token after `BEGIN <name>`: `iper` with `index = true`, or `group_num` without.
- `persistence`: `"none" | "replace" | "per_array" | "per_setting"`. Defaults to `"none"`. What a block means for the stress periods or occurrences after it:
  - `"none"`: nothing. Each occurrence stands alone (`solutiongroup`, `utl-obs` `continuous`, `utl-tas` `time`).
  - `"replace"`: a block replaces everything from the block before it (list-based stress packages, `gwf-hfb`, `gwf-csub`, `gwf-mvr`, `prt-prp`, output control).
  - `"per_array"`: a block updates only the arrays it names (`READASARRAYS` and `READARRAYGRID` packages).
  - `"per_setting"`: a block updates only the settings or rows it names (advanced packages, `utl-spc`, `utl-tvk`, `utl-tvs`, `*-sto`).
- `empty_clears`: `bool`. Whether an empty block (`BEGIN PERIOD k` / `END PERIOD`) clears what is active. `true` for `"replace"` blocks and for `READARRAYGRID` packages. `false` for `"none"`, `"per_setting"`, and `READASARRAYS` packages. The two array forms disagree, and the specification records the disagreement.

When a repeating period block holds a single list, the list is named `stress_period_data`.

#### Field ordering

Tagged fields come before untagged fields. In an input file, tagged fields may appear in any order. Untagged fields must appear in definition order, since nothing else identifies them.

An untagged list has no leading keyword, so it must be the last field in its block, and a block gets at most one. A tagged list, whose item begins with a keyword, may sit anywhere among the tagged fields.

### Fields

A field is one of ten types, told apart by `type`.

#### Shared attributes

- `name`: `string`. Required.
- `type`: `"keyword" | "string" | "integer" | "double" | "cellid" | "file" | "array" | "record" | "union" | "list"`. Required.
- `longname`: `string | null`. A descriptive name, for NetCDF and documentation.
- `description`: `string | null`.
- `optional`: `bool`. The field may be omitted.
- `when`: `string | null`. An option in the component's `options` block that switches the field on. On an observation field, an option of the component declaring the observation. With `when`, `optional = false` means required once the option is set, and `optional = true` means allowed only once the option is set.
- `default`: `Any | null`.
- `developmode`: `bool`. The field is unreleased.
- `netcdf`: `bool`. The field may be supplied through NetCDF input.
- `tagged`: `bool`. Defaults to `true`. The field begins with its own keyword. On four types it is derived and may not be declared: `keyword` (always `true`), `record` (its first field is tagged or a dynamic keyword), `union` (every arm is tagged), `list` (its item is tagged).
- `deprecated`: `string | null`. The MODFLOW 6 version that deprecated the field.
- `removed`: `string | null`. The version that removed it.
- `label`, `affects_values`: option classification. Required on top-level fields of the `options` block and rejected everywhere else. See [Option classification](#option-classification).

#### Scalars

##### `keyword`

A flag. Present means true.

- `aliases`: `[string]`. Other spellings MODFLOW 6 accepts.

##### `string`

- `valid`: `[string] | null`. Permitted values.
- `case_sensitive`: `bool`. Case is kept. MODFLOW 6 otherwise uppercases.
- `time_series`: `bool`. A `utl-ts` time-series name is accepted in place of a value.
- `pk`: `PrimaryKey | null`. Local primary key of a list item.
- `fk`: `ForeignKey | null`. Local foreign key. See [Local primary and foreign keys](#local-primary-and-foreign-keys).
- `dynamic`: `bool`. The first untagged string of a record is a keyword whose permitted values come from its `fk` target, as with `options.auxiliary` in `gwf-rcha`.

##### `integer`

- `valid`: `[int] | null`. Permitted values.
- `time_series`: `bool`. As for `string`.
- `index`: `bool | "signed"`. The value is a 1-based index in the file and 0-based in Python. `"signed"` means a 1-based magnitude with a sign that carries separate meaning, as in SFR reach connections.
- `pk`: `PrimaryKey | null`. Local primary key of a list item.
- `fk`: `ForeignKey | null`. Local foreign key, or a local bound (`<=dim`).
- `allow_zero`: `bool`. `0` means "no row". Requires `index = true` and an `fk`. Used by `gwf-lak` `outlets.lakeout` and `gwf-uzf` `packagedata.ivertcon`.

##### `double`

- `time_series`: `bool`. As for `string`.

##### `cellid`

A grid cell: `ncelldim` 1-based integers. Layer, row and column for DIS. Layer and cell2d for DISV. Node for DISU. Valid only as a column of a list item or in an observation field.

- `model`: `"model1" | "model2" | null`. Whose grid sets `ncelldim`. `null` is the component's own model. Exchanges and `gwf-gnc` have two models and must say which.
- `allow_zero`: `bool`. All zeros means "no cell" (`gwf-sfr` `packagedata.cellid`, `gwf-gnc` `cellidsj`).

##### `file`

A path to an external input or output file. Leading keywords such as `OBS6` or `TAB6` are not part of it. They are sibling `keyword` fields in the enclosing `record`.

- `direction`: `"in" | "out"`. Required.
- `mode_keyword`: `bool`. Defaults to `true`. `FILEIN` or `FILEOUT` precedes the path.
- `component`: `string | [string] | null`. For input files, a selector for the component the file holds.
- `component_ftype`: `string | null`. The sibling `string` field that names that component's `ftype` token (`mtype`, `exgtype`, `ftype`).
- `hosts`: `{string: string} | null`. Attributes of the child component that are written on this row of the parent and not in the child's own file. Keys are the child's attribute names, values are sibling columns:

```toml
# sim-nam: an exchange's model1 and model2 are on the EXCHANGES row
[blocks.exchanges.fields.exchanges.item.fields.exgfile]
type = "file"
direction = "in"
mode_keyword = false
component = "exchange"
component_ftype = "exgtype"
hosts = { model1 = "exgmnamea", model2 = "exgmnameb" }

# gwt-ssm: an SPC file's flow_package and mixed are on the FILEINPUT row
[blocks.fileinput.fields.fileinput.item.fields.spc6_filename]
type = "file"
direction = "in"
component = ["utl-spc", "utl-spca"]
hosts = { flow_package = "pname", mixed = "mixed" }
```

MODFLOW 6 does this in seven places, and `hosts` covers all seven: `sim-nam` (`models`, `exchanges`, `solutiongroup`), model name files (`packages`), `gwt-ssm` and `gwe-ssm` (`fileinput`), `gwf-lak` (`tables`), and `gwf-sfr` (`crosssections`, `period`).

#### Composites

##### `array`

An array of one scalar type.

- `dtype`: `"keyword" | "integer" | "double" | "string" | "cellid"`. Required.
- `shape`: `[string]`. Dimension expressions, fastest-varying first, as in `["ncol", "nrow", "nlay"]`. Empty means one-dimensional and as long as it turns out to be.
- `time_series`: `bool`. A `utl-tas` time-array series name is accepted.
- `layered`: `bool`. The `LAYERED` keyword is accepted.
- `index`: `bool | "signed"`. Valid when `dtype = "integer"`.
- `fk`: `ForeignKey | null`. A local `block.field` reference, for integer or string arrays.
- `model`, `allow_zero`: valid when `dtype = "cellid"`. They apply to each element.

An array inside a record whose length varies by row must be the last field of the record. Otherwise nobody can tell where it ends.

##### `record`

A fixed sequence of fields on one line. The one exception is a dynamic keyword followed by a `READARRAY`-format array, which runs over.

- `fields`: `{string: Scalar | Array | Record | Union}`. Required.

##### `union`

One of several alternatives. A union may not be an arm of another union.

- `arms`: `{string: Scalar | Array | Record}`. Required. The union is tagged when every arm is. An untagged union tries its arms in declaration order.

##### `list`

A sequence of records or unions. A list may not contain a list.

- `item`: `Record | Union`. Required.
- `shape`: `[string]`. Empty for any length, or one exact or bounded dimension expression, as in `["<=maxbound"]`.

### Option classification

Every top-level field of an `options` block states what kind of option it is:

- `label`: `"logical" | "layout" | "directive" | "mixed"`. Required.
  - `logical`: changes the problem MODFLOW 6 solves (`newton`, `perched`, `mover`, `surf_rate_specified`).
  - `layout`: changes how the input is written or stored and nothing else (`readasarrays`, `readarraygrid`, `k22overk`, `storagecoefficient`, `modelnames`, `local_xy`).
  - `directive`: controls output, diagnostics, or runtime I/O. The solution is the same (`print_input`, `save_flows`, `obs_filerecord`, `nogrb`).
  - `mixed`: changes both the encoding and the formulation. There is one, `head_based` in `gwf-csub`.
- `affects_values`: `bool`. The option changes what the stored values of other fields mean. `k22overk` does this to `k22`. `storagecoefficient` does it to `ss`.

`spec.option(component, option)` reads the classification off the field. An option shared by many components, such as `save_flows` or `print_input`, repeats its label in each. This is repetitive. It also means a component file can be read without opening another.

```toml
[blocks.options.fields.k22overk]
type = "keyword"
longname = "keyword to indicate K22 is ratio of K"
optional = true
label = "layout"
affects_values = true
```

Three classifications invite argument:

- `ts_filerecord` and `tas_filerecord` are `logical` with `affects_values`, not `layout`. Time series interpolate within a stress period. Period data cannot say the same thing without changing TDIS.
- `auxmultname` is `logical` with `affects_values`. MODFLOW 6 multiplies the bound value by the current auxiliary value every time it uses it, and the auxiliary value may come from a time series. The multiplier is part of the model.
- `readasarrays` and `readarraygrid` are `layout`. The list and array packages hold the same data in memory. The conversion is still not free: a list with two entries in one cell column has no array form, and the array forms have no boundnames.

Tools use the labels to keep the model apart from the way it happens to be written down. A tool built on xarray can put `logical` and `mixed` options in `Dataset.attrs` and `layout` and `directive` options in `Dataset.encoding`. A comparison of two models may ignore `directive` options. It may not ignore an `affects_values` option: either decode the values the option changes, or compare the option too.

### Dimensions

#### `dims`

`Component.dims` maps a dimension name to an `InputDim`:

- `value`: `string`. Required. An expression over input fields and other visible dimensions:
  - an input scalar (`"nlay"`, `"maxbound"`);
  - `len(field)`, the length of a self-sizing array (`"len(auxiliary)"`);
  - arithmetic (`"ncol * nrow"`, `"nseg - 1"`, `"nodes - 1"`);
  - `sum(block.column)`, the sum of an integer column of a local list (`"sum(packagedata.ncon)"`).
- `scope`: `"component" | "model" | "simulation"`. Defaults to `"component"`. Who can see the dimension:
  - `"component"`: this component, and subpackages that name it in `parent`.
  - `"model"`: every component attached to the same model. Grid dimensions (`nlay`, `nrow`, `ncol`, `ncpl`, `nodes`).
  - `"simulation"`: everyone. `nper` from `sim-tdis`.

A dimension known only at runtime goes in `runtime_dims`. It does not go here.

#### Local row-level column lookups

An array in a list item may take its length from a column of another list in the same component, written `block.column(fk_field)`. In `gwf-sfr`, `connectiondata.ic` has `shape = ["packagedata.ncon(ifno)"]`: follow `ifno` to its `packagedata` row and read `ncon`. Lookups into other components are not allowed.

#### Bounds

A shape element may begin with `<`, `<=`, `>`, or `>=`, as in `"<=maxbound"`. Without a prefix it is exact. `modflow_devtools.spec` exports `dim_value` to evaluate a shape expression, `dim_input` to invert a single-input one, and `split_bound` to separate the prefix.

### Local primary and foreign keys

Keys on input fields are local. They never leave the component file.

- `pk`: `true` or `{scope = "<column>"}`, on an `integer` or `string` column of a list item. One per list item at most. A scoped `pk` is unique within the sibling column named, as `(ifno, idv)` is in `gwf-sfr` diversions.
- `fk`: one of two things.
  - A local path, `"block.field"` or `{path = "block.field", scope = "<column>"}`. The target is a local `pk` column or a local string array such as `"options.auxiliary"`.
  - A local bound, `"<=dim"`, on an `integer` column with `index = true`. The target is row positions `1..dim`, as with `iexg` in exchange observations and `<=nexg`.

A reference to another component is not an `fk`. The component on the receiving end declares a role, and each consumer checks the reference. See [Roles](#roles) and [Cross-component rules](#cross-component-rules).

### JSON Schema and block rendering

`modflow_devtools/spec/schema.json` is the Draft 2020-12 JSON Schema for a component file. `component_json_schema()` generates it.

`Block.render()` and `Component.render()` produce the `BEGIN`/`END` templates printed in the MODFLOW 6 user guide. Pass `developmode=True` to include unreleased fields.

## Runtime memory

`[runtime_dims]` and `[memory]` describe the variables a component exposes through the Memory Manager and BMI. For API consumers `Spec` has `spec.runtime_dims_for(component)`, `spec.all_dims_for(component)`, `spec.settable_variables(component)`, and `spec.encoded_variables(component)`.

Memory entries may name input fields and options. Input fields never name memory.

### Runtime dimensions

A `[runtime_dims.<name>]` entry declares a dimension that exists only while MODFLOW 6 runs. It cannot appear in an input-file shape.

- `set_in`: `"ar" | "mc" | "rp" | "ad" | "fc" | "ca" | "cq"`. Required. The hook where the dimension is first set.
- `scope`: `"component" | "model" | "simulation"`. Defaults to `"component"`. Which components' memory shapes may use it.

### Memory variable attributes

A `[memory.<name>]` entry is a `MemoryScalar` (`type` is `"integer"`, `"double"`, `"string"`, or `"logical"`) or a `MemoryArray` (`type = "array"`, with `dtype` and `shape`). Both have:

- `set_in`: `Hook | [Hook] | null`. The hook or hooks where MODFLOW 6 overwrites the variable.
  - `"ar"` (Allocate and Read): once, at initialization.
  - `"mc"` (Map Connections): once, at solution initialization.
  - `"rp"` (Read and Prepare): at the start of each stress period.
  - `"ad"` (Advance): at the start of each time step.
  - `"fc"` (Formulate): every solver iteration. Never `settable`.
  - `"ca"` (Calculate): during the linear solve.
  - `"cq"` (Calculate Flows): after convergence. Never `settable`.
- `settable`: `bool`. The variable is a physical or numerical parameter that a BMI client may write. Everything else is read-only: state, directives, layout flags, dimensions, IDM staging buffers.
- `logical_source`: `string | [string] | null`. The logical attribute or columns the variable holds: `["stage", "cond", "rbot"]` for `bound` in `gwf-riv`, `"k22"` for `k22` in `gwf-npf`.
- `file_source`: `string | [string] | null`. The input field or fields the variable is loaded from, if it is loaded directly.
- `encoding_flags`: `[string] | null`. Layout or mixed options that, when set, change the units or meaning of the stored values: `["k22overk"]` on `gwf-npf` `k22`, `["storagecoefficient"]` on `gwf-sto` `ss`, `["length_conversion", "time_conversion"]` on `chf-dfw` `manningsn`.
- `description`: `string | null`. Notes for API users.
- `output`: `bool | null`. The variable is listed by BMI `get_output_var_names()`.
- `budget`: `string | null`. The budget file term (`"WEL"`, `"FLOW-JA-FACE"`).
- `obs_type`: `string | null`. The matching `utl-obs` observation type (`"HEAD"`, `"WEL"`).

## Validation

Loading a `Spec` checks each component by itself. A top-level `options` field without a `label` fails. A role name that is not one of the four fails.

`validate(spec)` and `check_strict(spec)` then check what a single file cannot:

- A model's `solution` and `discretizations` exist.
- A `variant` names a base that exists and is not itself a variant, and an option on the variant labeled `layout` or `mixed`.
- A `[roles]` entry resolves to a local primary key or a visible dimension, and its `when` names an option of the component.
- A memory array shape uses only dimensions visible in `dims` or `runtime_dims`.
- A memory `file_source` names an input field of the component. A `logical_source` resolves on the component, its variant family, or its model's dependent variable.
- A memory `encoding_flags` entry is an option of the component labeled `layout` or `mixed`.
- Nothing set in `fc` or `cq` is `settable`, and nothing backed by a `directive` or `layout` option is `settable`.

## Appendix: Design rationale

### One file per component

MODFLOW 6 owns the logical metadata, the input layout and the runtime memory, and releases them together. Nearly all of it is per-component and refers to fields, dimensions and options of the same component. So it goes in one file, in separate sections. A change to a package is a change to one file.

Option labels and roles are written out in every component that has them. A shared table would be shorter. It would also be a second place to look and a second thing to keep in step.

### Why `hosts` and not parameter passing

Earlier DFN prototypes treated attributes like an exchange's `model1` and `model2`, written in `sim-nam`, or an SPC file's `flow_package`, written in SSM, as parameters handed down from parent to child (`params` and `File.args`). That turns the file schema into an attribute grammar, which suits a syntax tree. A MODFLOW 6 simulation is a shallow graph. The parameters had to be forwarded through intermediate files, `model1` and `model2` through the exchange to `gwf-gnc` and `gwf-mvr`, and lookups in the other direction, such as `flow_model`, were still missing.

`File.hosts` replaces `params`, `File.args` and cross-component foreign keys with one annotation: these attributes of the child are stored on this row of the parent. After that, a parser needs only three things from outside the file it is reading. Scoped dimensions (`nlay`, `nrow`, `ncol`, `ncpl`, `nodes`, `nper`). `ncelldim` for each `cellid`, with `"model1"` or `"model2"` on the six two-model components. And, for `utl-obs`, the `[observations]` forms of the component that owns the file.

### Why cross-component rules are left to consumers

The cross-component rules are joins over models, exchanges, solutions, packages, options, roles and observations, plus one reachability check (SFR reaches must not form a cycle). They could be stated once, executably, in SQL or a rule language. Every consumer would then have to copy its simulation into that engine's tables before running anything. The copying is most of the work and is different for each consumer. The rules are a few lines in any language once the simulation is in hand. So the specification shares the data and leaves the checks where they are.

### Variants

`gwf-rch` and `gwf-rcha`, or `gwf-wel` and `gwf-welg`, are two encodings of one package. Going from the list form to the array form does not always work. For `gwf-rcha` it needs at most one recharge entry per cell column per stress period, no `BOUNDNAMES`, and a layered DIS or DISV grid.

Each of the eight variant packages records `variant = { base = ..., option = ... }`. Validators and conversion tools use it to find the shared logical fields, and nobody has to maintain the same schema twice.
