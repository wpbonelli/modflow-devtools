# MODFLOW 6 component specification

This document describes a tentative specification system for MODFLOW 6, to eventually deprecate the [definition (DFN) file specification system](https://modflow6.readthedocs.io/en/latest/_dev/dfn.html).

Like with DFN files, in this system each component is specified by one file. in which each component may define its logical structure, input-file layouts, and runtime memory layout separately. By comparison, the existing DFN system mixes logical and layout information in one flat list of variables. It will be convenient to continue to call the specification file a "definition" file. To avoid confusion with the pre-existing definition file system, the latter will be referred to as such, e.g. "prior", "existing", or "pre-existing".

The `modflow_devtools.spec` module exposes a Python object model for the new specification and provides validation and conversion utilities. This module is experimental and may change without notice until version 2.x.

- [Overview](#overview)
- [Example](#example)
- [Definition file specification](#definition-file-specification)
  - [Simulation](#simulation)
  - [Model](#model)
  - [Package](#package)
  - [Blocks](#blocks)
  - [Fields](#fields)
  - [Option classification](#option-classification)
  - [Dimensions](#dimensions)
  - [Local primary and foreign keys](#local-primary-and-foreign-keys)
  - [Observations](#observations)
  - [Roles](#roles)
  - [Rules](#rules)
- [Runtime memory](#runtime-memory)
  - [Runtime dimensions](#runtime-dimensions)
  - [Memory variable attributes](#memory-variable-attributes)
- [Recipes](#recipes)
  - [Option with a value](#option-with-a-value)
  - [Input file option](#input-file-option)
  - [Output file option](#output-file-option)
  - [Grid array](#grid-array)
  - [Auxiliary and boundname columns](#auxiliary-and-boundname-columns)
  - [Tables that refer to each other](#tables-that-refer-to-each-other)
  - [Period settings](#period-settings)
  - [Array-based period data](#array-based-period-data)

## Overview

A MODFLOW 6 simulation is a graph of interacting components, resembling a tree: the simulation at the root, the time discretization, hydrologic process models, exchanges between pairs of models, numerical solutions for one or more models, and packages and utilities attached to the simulation, models, or other packages.

A specification directory contains one definition file per component, `<component>.toml` or `<component>.json`. All files in a directory must use the same format. TOML files most closely resemble the pre-existing DFN file format, so TOML is used here.

```text
<spec_dir>/
├── sim-nam.toml  # simulation
├── gwf-nam.toml  # model
├── gwf-riv.toml  # package
└── ...
```

The specification has a `schema_version` following SemVer, starting at `0.1.0` and tentatively to be promoted to `1.0.0` when stable. It is independent of the `modflow-devtools` package version. All component files in a specification must agree on `schema_version`.

## Example

This is an abridged definition file for the constant-head package, `gwf-chd.toml`. Descriptions and some fields are left out.

```toml
name = "gwf-chd"
type = "package"
schema_version = "0.1.0"
parent = "gwf-nam"
ftype = "CHD6"
multi = true
subtype = "stress"

[dims.maxbound]
value = "maxbound"

[runtime_dims.nbound]
set_in = "rp"

[blocks.options.fields.boundnames]
type = "keyword"
optional = true
label = "logical"

[blocks.options.fields.print_input]
type = "keyword"
optional = true
label = "directive"

[blocks.options.fields.obs_filerecord]
type = "record"
optional = true
label = "directive"

[blocks.options.fields.obs_filerecord.fields.obs6]
type = "keyword"

[blocks.options.fields.obs_filerecord.fields.obs6_filename]
type = "file"
tagged = false
direction = "in"
component = "utl-obs"

[blocks.dimensions.fields.maxbound]
type = "integer"

[blocks.period.header]
persistence = "replace"
empty_clears = true

[blocks.period.header.field]
name = "iper"
type = "integer"
tagged = false
index = true

[blocks.period.fields.stress_period_data]
type = "list"
shape = ["<=maxbound"]

[blocks.period.fields.stress_period_data.item]
type = "record"

[blocks.period.fields.stress_period_data.item.fields.cellid]
type = "cellid"
tagged = false

[blocks.period.fields.stress_period_data.item.fields.head]
type = "double"
tagged = false
time_series = true

[blocks.period.fields.stress_period_data.item.fields.boundname]
type = "string"
optional = true
when = "boundnames"
tagged = false

[memory.nodelist]
type = "array"
dtype = "integer"
shape = ["nbound"]
set_in = "rp"
settable = true
logical_source = "cellid"
file_source = "cellid"
```

It describes input files with this layout. Square brackets mark optional input, angle brackets mark values, and `@` marks a value that may be a time series name:

```text
BEGIN OPTIONS
  [BOUNDNAMES]
  [PRINT_INPUT]
  [OBS6 FILEIN <obs6_filename>]
END OPTIONS

BEGIN DIMENSIONS
  MAXBOUND <maxbound>
END DIMENSIONS

BEGIN PERIOD <iper>
  <cellid(ncelldim)> <@head@> [<boundname>]
  <cellid(ncelldim)> <@head@> [<boundname>]
  ...
END PERIOD
```

For example, in a model with a DIS grid, where a cell ID is a layer, row, and column:

```text
BEGIN OPTIONS
  BOUNDNAMES
  PRINT_INPUT
  OBS6 FILEIN model.chd.obs
END OPTIONS

BEGIN DIMENSIONS
  MAXBOUND 2
END DIMENSIONS

BEGIN PERIOD 1
  1 1 1 10.0 upstream
  1 1 10 5.0 downstream
END PERIOD
```

Reading the definition file from the top:

- **Component attributes.** The file defines a package that attaches to a GWF model (`parent`), appears in the model name file as `CHD6` (`ftype`), and may appear there more than once (`multi`). See [Definition file specification](#definition-file-specification).
- **Dimensions.** `maxbound` is read from the input file, so it can size input. `nbound`, the number of boundaries active in the current stress period, is known only at runtime, so it can size only memory variables. See [Dimensions](#dimensions) and [Runtime dimensions](#runtime-dimensions).
- **Options.** A `keyword` field is a flag: present or absent. A `record` puts several fields on one line, here the keyword `OBS6` followed by a file path. Every option has a `label` saying what kind of option it is. See [Option classification](#option-classification).
- **Tagged and untagged fields.** By default a field is written as its own name followed by its value, as with `MAXBOUND 2`. With `tagged = false` only the value is written, as with `head`.
- **Period block.** The `header` gives the token after `BEGIN PERIOD`. With `persistence = "replace"`, each period block replaces the previous one's data, which otherwise stays in effect. See [Blocks](#blocks).
- **List.** A `list` repeats its `item`, one per line. `shape = ["<=maxbound"]` allows up to `maxbound` lines. `boundname` is accepted only when the `boundnames` option is set. See [Fields](#fields).
- **Memory.** `nodelist` is an array in MODFLOW 6's memory holding the cell of each active boundary, set at the start of each stress period. See [Runtime memory](#runtime-memory).

## Definition file specification

A component definition file defines a simulation, model, or package. The sections below describe each part of the file. See [Recipes](#recipes) for common input patterns and how to define them.

In the attribute tables, an attribute whose default is `null` may be left out or, in JSON, set to `null`. Examples name the component they come from and leave out descriptions and some attributes. Where a field needs only a few attributes, they use TOML inline tables, so

```toml
# gwf-chd
[blocks.period.fields.stress_period_data.item.fields]
cellid = { type = "cellid", tagged = false }
head = { type = "double", tagged = false, time_series = true }
```

means the same as giving `cellid` and `head` a table each. TOML does not allow adding to an inline table later, so a field whose own `fields`, `arms`, or `item` come under a separate header needs a header too.

All components share these attributes:

| Attribute | Type | Default | Description |
|---|---|---|---|
| `type` | string | required | `"simulation"`, `"model"`, or `"package"`. |
| `name` | string | required | Hyphenated component name, such as `"gwf-chd"`. |
| `schema_version` | string | latest | Specification version. |
| `parent` | string or list | `null` | Components this one can attach to. See [below](#parent). |
| `ftype` | string | `null` | File type token used in name files, such as `"CHD6"` or `"GWF6-GWF6"`. Variants share their base component's token. `null` only for `sim-nam`. |
| `developmode` | bool | `false` | Marks an unreleased component, allowed only in develop-mode builds. If a model sets this, any exchanges and packages which can be connected to the model must also set it. |
| `dims` | table | `null` | Dimensions resolvable from input fields. See [Dimensions](#dimensions). |
| `runtime_dims` | table | `null` | Dimensions resolvable only at runtime. See [Runtime dimensions](#runtime-dimensions). |
| `roles` | table | `null` | Roles implemented by this component. See [Roles](#roles). |
| `blocks` | table | `null` | Input blocks in file order. See [Blocks](#blocks). |
| `observations` | table | `null` | Observation types accepted in an attached `utl-obs` file, keyed by lower-case type name. See [Observations](#observations). |
| `memory` | table | `null` | Memory-managed runtime variables, keyed by lower-case name. See [Runtime memory](#runtime-memory). |

#### `parent`

`parent` is one selector or a list of them. A selector is one of:

- a component name, such as `"gwf-nam"`
- a component type: `"simulation"`, `"model"`, or `"package"`
- a package subtype: `"solution"`, `"exchange"`, `"stress"`, `"advanced"`, or `"utility"`
- `"*"`, for any parent

Only the simulation has no parent.

Certain attributes are conditional on which kind of component the file defines.

### Simulation

The root of the file hierarchy. Has no `parent` and no other special attributes.

### Model

A hydrologic process model. Extra attributes include:

| Attribute | Type | Default | Description |
|---|---|---|---|
| `dependent_variable` | string | `null` | Name of the computed state variable, such as `"head"` for `gwf-nam`. `null` for `prt-nam`. |
| `solution` | string | `null` | Required numerical solution type, `"sln-ims"` or `"sln-ems"`. |
| `discretizations` | list | `[]` | Discretization packages the model accepts. |

```toml
# gwf-nam
name = "gwf-nam"
type = "model"
parent = "sim-nam"
ftype = "GWF6"
dependent_variable = "head"
solution = "sln-ims"
discretizations = ["gwf-dis", "gwf-disv", "gwf-disu"]
```

### Package

A package is any component that is not a model or the simulation. Extra attributes include:

| Attribute | Type | Default | Description |
|---|---|---|---|
| `multi` | bool | `false` | Whether multiple instances may attach to the same parent. |
| `subtype` | string | `null` | `"solution"`, `"exchange"`, `"stress"`, `"advanced"`, or `"utility"`. Used by `parent` selectors, by a `file` field's `component` selectors, and in code generation. |
| `variant` | table | `null` | Links an alternate encoding of a package to its base component. |

A single logical concept can have multiple input file representations. For example, areal recharge can be written as a list-based package (GWF-RCH) or a layer-array package variant (GWF-RCHA).

A `variant` has two attributes, both required:

| Attribute | Type | Description |
|---|---|---|
| `base` | string | The list-based component with the same logical fields. |
| `option` | string | The option that selects the alternate encoding, `"readasarrays"` or `"readarraygrid"`. Its label must be `layout` or `mixed`. |

```toml
# gwf-rcha
name = "gwf-rcha"
type = "package"
parent = "gwf-nam"
ftype = "RCH6"
multi = true
subtype = "stress"
variant = { base = "gwf-rch", option = "readasarrays" }
```

Variants such as `gwf-rch` / `gwf-rcha` and `gwf-wel` / `gwf-welg` are different file encodings of the same logical package. A list package's input can be converted to the array form only under certain conditions (for example, at most one recharge entry per cell column per stress period, no `BOUNDNAMES`, and a layered DIS/DISV grid for `gwf-rcha`).

### Blocks

A block represents a `BEGIN <name>` / `END <name>` section in an MF6 input file. A `[blocks]` section in the definition file specifies blocks in the component's input file.

| Attribute | Type | Default | Description |
|---|---|---|---|
| `name` | string | table key | Block name. |
| `fields` | table | required | Fields in definition order. See [Fields](#fields). |
| `header` | table | `null` | Describes the token after `BEGIN <name>`. A block with a header may repeat. |
| `write_if_empty` | bool | `false` | Whether a writer must emit the block even when all its fields are absent. |

A block's optionality is derived: a block is optional if and only if all of its fields are optional.

#### `header`

| Attribute | Type | Default | Description |
|---|---|---|---|
| `field` | field | required | The token on the `BEGIN` line. Must give its `name` explicitly. |
| `persistence` | string | `"none"` | How values carry forward to later blocks. |
| `empty_clears` | bool | `false` | Whether an empty block clears the values in effect. |

The values of `persistence` are:

| Value | Meaning | `empty_clears` | Used by |
|---|---|---|---|
| `"none"` | Nothing carries forward. | `false` | `sim-nam` `solutiongroup`, `utl-obs` `continuous`, `utl-tas` `time` |
| `"replace"` | Each block replaces everything from the previous one. | `true` | list-based stress packages, `gwf-hfb`, `gwf-csub`, `gwf-mvr`, `prt-prp`, output control |
| `"per_array"` | Each block replaces only the arrays it contains. | `true` for `READARRAYGRID`, `false` for `READASARRAYS` | array-based stress packages |
| `"per_setting"` | Each block replaces only the settings or rows it contains. | `false` | advanced packages, `utl-spc`, `utl-tvk`, `utl-tvs`, storage packages |

```toml
# gwf-chd
[blocks.period.header]
field = { name = "iper", type = "integer", tagged = false, index = true }
persistence = "replace"
empty_clears = true
```

With this header, the boundaries below are active in periods 1 to 4, and none are active from period 5 on:

```text
BEGIN PERIOD 1
  1 1 1 10.0
  1 1 10 5.0
END PERIOD

BEGIN PERIOD 5
END PERIOD
```

When a repeating period block holds a single list field, that list is uniformly named `stress_period_data`.

#### Field ordering

Within a block:

- Tagged fields must be defined before untagged fields.
- Tagged fields may appear in any order in an input file. Untagged fields must appear in definition order.
- There may be at most one untagged list, and it must be the last field.
- A tagged list, whose item begins with a keyword, may appear anywhere among the tagged fields.

### Fields

A field's `type` determines what it represents and which attributes it accepts:

| Type | Represents |
|---|---|
| [`keyword`](#keyword) | A flag, on when the keyword is present |
| [`string`](#string) | A word or name |
| [`integer`](#integer) | An integer |
| [`double`](#double) | A floating-point number |
| [`cellid`](#cellid) | A grid cell |
| [`file`](#file) | A path to a file |
| [`array`](#array) | Many values of one scalar type |
| [`record`](#record) | Several fields on one line |
| [`union`](#union) | One of several alternatives |
| [`list`](#list) | Many lines with the same structure |

The first six are scalars. The rest are composites, built from other fields.

#### Shared attributes

| Attribute | Type | Default | Description |
|---|---|---|---|
| `name` | string | table key | Field name. Required in a block header's `field`. |
| `type` | string | required | One of the types above. |
| `longname` | string | `null` | Descriptive name for NetCDF and documentation. |
| `description` | string | `null` | Detailed description. |
| `tagged` | bool | `true` | Whether the field begins with its own name in the input file. See [below](#tagged). |
| `optional` | bool | `false` | Whether the field may be omitted. |
| `when` | string | `null` | Option that switches this field on. See [below](#when). |
| `default` | any | `null` | Default value. |
| `label` | string | `null` | Kind of option. Required on top-level fields of the `options` block, not allowed elsewhere. See [Option classification](#option-classification). |
| `netcdf` | bool | `false` | Whether the field may be supplied via NetCDF input. |
| `developmode` | bool | `false` | Marks an unreleased field. |
| `deprecated` | string | `null` | MF6 version in which the field was deprecated. |
| `removed` | string | `null` | MF6 version in which the field was removed. |

##### `tagged`

A tagged field is written as its name, then its value. An untagged field is written as its value alone, and is identified by its position. Fields that make up the columns of a list are usually untagged.

| Definition | Input |
|---|---|
| `maxbound = { type = "integer" }` | `MAXBOUND 2` |
| `head = { type = "double", tagged = false }` | `10.0` |

Set `tagged` only on `string`, `integer`, `double`, `cellid`, `file`, and `array` fields. For other types it is derived:

- a `keyword` is always tagged
- a `record` is tagged if its first field is tagged or [`dynamic`](#string)
- a `union` is tagged if all of its arms are
- a `list` is tagged if its item is

##### `when`

`when` names a field in the component's `options` block. The field is accepted only when that option is set. `optional` then says whether it is required:

| `when` | `optional` | Meaning |
|---|---|---|
| not set | `false` | Required |
| not set | `true` | Optional |
| set | `false` | Required if the option is set, otherwise not allowed |
| set | `true` | Optional if the option is set, otherwise not allowed |

In an [observation](#observations) field, `when` names an option of the component that declares the observation.

#### Scalars

##### `keyword`

A flag, on when the keyword is present.

| Attribute | Type | Default | Description |
|---|---|---|---|
| `aliases` | list of strings | `[]` | Alternative spellings accepted by MF6. |

```toml
# gwf-npf
[blocks.options.fields]
k22overk = { type = "keyword", optional = true, label = "layout" }
```

```text
K22OVERK
```

##### `string`

| Attribute | Type | Default | Description |
|---|---|---|---|
| `valid` | list of strings | `null` | Permitted values. |
| `case_sensitive` | bool | `false` | Preserves case, where MF6 would otherwise convert to upper case. |
| `time_series` | bool | `false` | Accepts the name of a `utl-ts` time series. |
| `pk` | bool or table | `null` | Marks a [primary key](#local-primary-and-foreign-keys). |
| `fk` | string or table | `null` | Refers to a [primary key](#local-primary-and-foreign-keys). |
| `dynamic` | bool | `false` | Marks a keyword whose permitted values come from elsewhere in the input. Allowed only on the first field of a record, with `tagged = false` and an `fk` naming the source of the values. See [Array-based period data](#array-based-period-data). |

```toml
# gwf-npf
[blocks.options.fields.alternative_cell_averaging]
type = "string"
valid = ["logarithmic", "amt-lmk", "amt-hmk"]
optional = true
label = "logical"
```

```text
ALTERNATIVE_CELL_AVERAGING AMT-LMK
```

##### `integer`

| Attribute | Type | Default | Description |
|---|---|---|---|
| `valid` | list of integers | `null` | Permitted values. |
| `time_series` | bool | `false` | Accepts the name of a `utl-ts` time series. |
| `index` | bool or `"signed"` | `false` | Marks an index, 1-based in the input file and 0-based in Python. `"signed"` marks an index whose sign carries separate meaning, such as flow direction in SFR reach connections. |
| `pk` | bool or table | `null` | Marks a [primary key](#local-primary-and-foreign-keys). |
| `fk` | string or table | `null` | Refers to a [primary key](#local-primary-and-foreign-keys) or a range of row numbers. |
| `allow_zero` | bool | `false` | Allows `0` to mean "no row". Requires `index = true` and an `fk`. |

```toml
# gwf-lak
[blocks.outlets.fields.outlets.item.fields]
outletno = { type = "integer", tagged = false, index = true, pk = true }
lakein = { type = "integer", tagged = false, index = true, fk = "packagedata.ifno" }
lakeout = { type = "integer", tagged = false, index = true, fk = "packagedata.ifno", allow_zero = true }
```

These are the first three columns of a row. Here outlet 1 drains lake 2, and `0` means the water leaves the model:

```text
1 2 0
```

##### `double`

| Attribute | Type | Default | Description |
|---|---|---|---|
| `time_series` | bool | `false` | Accepts the name of a `utl-ts` time series. |

```toml
# gwf-chd
[blocks.period.fields.stress_period_data.item.fields]
head = { type = "double", tagged = false, time_series = true }
```

The value may be a number or a time series name. In these rows it follows a cell ID:

```text
1 1 1 10.0
1 1 10 tide
```

##### `cellid`

A grid cell, written as 1-based integers: layer, row, and column for DIS, layer and 2D cell number for DISV, or node number for DISU. The number of integers is the dimension `ncelldim`. Valid only as a column in a list item or in an observation field.

| Attribute | Type | Default | Description |
|---|---|---|---|
| `model` | string | `null` | Which model's grid the cell belongs to: `null` for the component's own model, `"model1"` or `"model2"` in exchanges and `gwf-gnc`. |
| `allow_zero` | bool | `false` | Allows all zeros to mean "no cell". |

```toml
# exg-gwfgwf
[blocks.exchangedata.fields.exchangedata.item.fields]
cellidm1 = { type = "cellid", tagged = false, model = "model1" }
cellidm2 = { type = "cellid", tagged = false, model = "model2" }
```

If both models use DIS grids, these two columns are written as six integers:

```text
1 1 10 1 1 1
```

##### `file`

Information defining a single entity can be split across multiple MODFLOW 6 input files. For example, a simulation namefile may specify that an exchange links two, where the exchange is otherwise specified by its own input file.

In cases such as these, where some of a component's attributes are written in another component's input file, the [`file`](#file) field binds two component definitions. A `file` field is a path to an input or output file. A keyword before it, such as `OBS6`, is a separate `keyword` field in the same record.

| Attribute | Type | Default | Description |
|---|---|---|---|
| `direction` | string | required | `"in"` or `"out"`. |
| `direction_keyword` | bool | `true` | Whether `FILEIN` or `FILEOUT` precedes the path. |
| `component` | string or list | `null` | The component the file belongs to. Takes the same selectors as [`parent`](#parent). |
| `columns` | table | `null` | Neighboring columns that describe the file's component. See below. |

`columns` maps any of these keys to column names:

- `ftype`: the column holding the file's `ftype`. Required if `component` matches components with different `ftype`s.
- `model1`, `model2`: the columns naming an exchange's first and second models. These are the models that a [`cellid`](#cellid)'s `model` refers to.

For example, an exchange's file type and two model names are written in the simulation name file, next to the path to the exchange file:

```toml
# sim-nam
[blocks.exchanges.fields.exchanges.item.fields.exgtype]
type = "string"
tagged = false

[blocks.exchanges.fields.exchanges.item.fields.exgfile]
type = "file"
tagged = false
direction = "in"
direction_keyword = false
component = "exchange"
columns = { ftype = "exgtype", model1 = "exgmnamea", model2 = "exgmnameb" }

[blocks.exchanges.fields.exchanges.item.fields.exgmnamea]
type = "string"
tagged = false
fk = "models.mname"

[blocks.exchanges.fields.exchanges.item.fields.exgmnameb]
type = "string"
tagged = false
fk = "models.mname"
```

```text
GWF6-GWF6 simulation.exg GWF_Model_1 GWF_Model_2
```

#### Composites

##### `array`

Many values of one scalar type.

| Attribute | Type | Default | Description |
|---|---|---|---|
| `dtype` | string | required | `"keyword"`, `"integer"`, `"double"`, `"string"`, or `"cellid"`. |
| `shape` | list of strings | `[]` | Dimensions, fastest-varying first. See [Shapes](#shapes). Empty means a 1D array whose length is the number of values given. |
| `layered` | bool | `false` | Accepts the `LAYERED` keyword, with values given layer by layer. |
| `time_series` | bool | `false` | Accepts the name of a time series, or of a `utl-tas` time-array series. |
| `index` | bool or `"signed"` | `false` | As for [`integer`](#integer). Requires `dtype = "integer"`. |
| `fk` | string | `null` | Refers to a [primary key](#local-primary-and-foreign-keys). Requires `dtype` `"integer"` or `"string"`. |
| `model`, `allow_zero` | | | As for [`cellid`](#cellid). Require `dtype = "cellid"`. |

A tagged array with a shape is written as its name, then the values on the following lines:

```toml
# gwf-dis
[blocks.griddata.fields.botm]
type = "array"
dtype = "double"
shape = ["ncol", "nrow", "nlay"]
layered = true
netcdf = true
```

```text
BOTM LAYERED
  CONSTANT 0.0
  CONSTANT -10.0
```

An array without a shape, or inside a record, is written on one line:

```toml
# gwf-chd
[blocks.options.fields.auxiliary]
type = "array"
dtype = "string"
optional = true
label = "logical"
```

```text
AUXILIARY concentration temperature
```

An array inside a record whose length varies from row to row must be the last field in the record. See [Tables that refer to each other](#tables-that-refer-to-each-other).

##### `record`

Several fields on one line. The exception is a record whose `dynamic` keyword is followed by an array, which takes more than one line.

| Attribute | Type | Default | Description |
|---|---|---|---|
| `fields` | table | required | Scalars, arrays, records, or unions, in order. |

```toml
# gwf-npf
[blocks.options.fields.rewet_record]
type = "record"
optional = true
label = "logical"

[blocks.options.fields.rewet_record.fields]
rewet = { type = "keyword" }
wetfct = { type = "double" }
iwetit = { type = "integer" }
ihdwet = { type = "integer" }
```

```text
REWET WETFCT 1.0 IWETIT 1 IHDWET 0
```

The record's own name, `rewet_record`, does not appear in the input.

##### `union`

One of several alternatives, called arms.

| Attribute | Type | Default | Description |
|---|---|---|---|
| `arms` | table | required | Scalars, arrays, or records. An arm cannot be another union. |

If every arm is tagged, the keyword identifies the arm. Otherwise, arms are tried in definition order.

```toml
# gwf-oc
[blocks.period.fields.stress_period_data.item.arms.saverecord]
type = "record"
optional = true

[blocks.period.fields.stress_period_data.item.arms.saverecord.fields]
save = { type = "keyword" }
rtype = { type = "string", tagged = false, valid = ["HEAD", "BUDGET"] }

[blocks.period.fields.stress_period_data.item.arms.saverecord.fields.ocsetting]
type = "union"

[blocks.period.fields.stress_period_data.item.arms.saverecord.fields.ocsetting.arms]
all = { type = "keyword" }
first = { type = "keyword" }
last = { type = "keyword" }
frequency = { type = "integer" }
steps = { type = "array", dtype = "integer", shape = ["<=nstp"] }
```

```text
SAVE HEAD ALL
SAVE BUDGET FREQUENCY 5
SAVE HEAD STEPS 6 12 23
```

##### `list`

Many lines with the same structure.

| Attribute | Type | Default | Description |
|---|---|---|---|
| `item` | record or union | required | One line of the list. |
| `shape` | list of strings | `[]` | At most one dimension, giving the exact or maximum number of lines. See [Shapes](#shapes). Empty means any number. |

A list cannot contain another list.

```toml
# gwf-disv
[blocks.vertices.fields.vertices]
type = "list"
shape = ["nvert"]

[blocks.vertices.fields.vertices.item]
type = "record"

[blocks.vertices.fields.vertices.item.fields]
iv = { type = "integer", tagged = false, index = true, pk = true }
xv = { type = "double", tagged = false }
yv = { type = "double", tagged = false }
```

```text
1 0.0 1.0
2 0.5 1.0
3 1.0 1.0
```

### Option classification

Every top-level field in a component's `options` block has a `label` saying what kind of option it is:

| Label | Meaning | Examples |
|---|---|---|
| `logical` | Changes the physical or mathematical problem solved by MODFLOW 6. | `newton`, `perched`, `mover`, `surf_rate_specified` |
| `layout` | Changes only how input data is encoded or stored. | `readasarrays`, `readarraygrid`, `k22overk`, `storagecoefficient`, `modelnames`, `local_xy` |
| `directive` | Controls output, diagnostics, or runtime I/O, without changing the solution. | `print_input`, `save_flows`, `obs_filerecord`, `nogrb` |
| `mixed` | Changes both data encoding and numerical formulation. | `head_based` in `gwf-csub` |

To choose a label, ask whether setting the option can change the solution. If not, it is a `directive`. If so, and the same problem could be written without the option by giving different input values, it is `layout`. Otherwise it is `logical`, or `mixed` if it does both.

Options that many components share, such as `save_flows` and `print_input`, repeat their label in each component.

Some classifications of shared options are not obvious:

- `ts_filerecord` and `tas_filerecord` are `logical`, not `layout`. Time series and time-array series interpolate within a stress period, which period data cannot express without changing TDIS.
- `auxmultname` is `logical`. MODFLOW 6 multiplies the bound value by the current auxiliary value at every use, and that value may come from a time series, so the multiplier is part of the model.
- `readasarrays` and `readarraygrid` are `layout`. The list-based and array-based packages hold the same data in memory, but converting a list to arrays fails when a cell column has more than one entry, and the array forms have no boundnames.

Tools use these classifications to separate logical model data from layout and directive encoding metadata (for example, placing `logical`/`mixed` options in xarray `Dataset.attrs` and `layout`/`directive` options in `Dataset.encoding`, or ignoring `directive` options when comparing models).

### Dimensions

A dimension is a named size, used in the shapes of arrays and lists.

#### `dims`

The `[dims]` section defines dimensions that can be worked out from input.

| Attribute | Type | Default | Description |
|---|---|---|---|
| `value` | string | required | Expression giving the dimension's value. |
| `scope` | string | `"component"` | Which components can use the dimension. |

A `value` is one of:

| Expression | Meaning | Example |
|---|---|---|
| name | The value of an input field or another dimension | `"nlay"` |
| `len(field)` | The length of an array without a shape | `"len(auxiliary)"` |
| arithmetic | A combination of other dimensions | `"nlay * nrow * ncol"` |
| `sum(block.column)` | The sum of an integer column in a list | `"sum(packagedata.nlakeconn)"` |

A `scope` is one of:

| Scope | Visible to | Used for |
|---|---|---|
| `"component"` | This component, and subpackages that name it in `parent` | Most dimensions |
| `"model"` | Any component attached to the same model type | Grid dimensions |
| `"simulation"` | All components | `nper` in `sim-tdis` |

```toml
# gwf-dis
[dims]
nlay = { value = "nlay", scope = "model" }
nrow = { value = "nrow", scope = "model" }
ncol = { value = "ncol", scope = "model" }
ncpl = { value = "nrow * ncol", scope = "model" }
nodes = { value = "nlay * nrow * ncol", scope = "model" }
ncelldim = { value = "3", scope = "model" }
```

Runtime-only dimensions belong in `runtime_dims`, never in `dims`.

#### Shapes

Each element of a `shape` is one of:

| Element | Meaning | Example |
|---|---|---|
| dimension | A dimension visible to the component | `"nlay"` |
| dimension plus or minus an integer | An offset from a dimension | `"ncol + 1"` |
| column | In a list item, an earlier column in the same row | `"ncvert"` |
| `block.column(fk_field)` | In a list item, a column in another list's matching row | `"packagedata.ncon(ifno)"` |

The last form follows `fk_field` to the row it refers to and reads `column` there. See [Tables that refer to each other](#tables-that-refer-to-each-other). The other list must be in the same component.

A shape element is exact unless prefixed with `<`, `<=`, `>`, or `>=`. For example, `"<=maxbound"` means at most `maxbound`.

### Local primary and foreign keys

A primary key (`pk`) identifies a row of a list. A foreign key (`fk`) refers to one. Both are **local**: they apply within a single component.

A `pk` goes on an `integer` or `string` column, at most one per list:

| Value | Meaning |
|---|---|
| `true` | Unique within the list. |
| `{ scope = "<column>" }` | Unique among rows with the same value of another column. |

An `fk` is one of:

| Value | Meaning |
|---|---|
| `"block.field"` | Refers to a `pk` column, or to a string array such as `options.auxiliary`. |
| `{ path = "block.field", scope = "<column>" }` | Refers to a scoped `pk`. |
| `"<=dim"` | Refers to a row by number, from 1 to `dim`. For an `integer` with `index = true`. |

For example, SFR diversions are numbered separately for each reach, so diversion 1 of reach 4 and diversion 1 of reach 7 are different rows:

```toml
# gwf-sfr
[blocks.diversions.fields.diversions.item.fields]
ifno = { type = "integer", tagged = false, index = true, fk = "packagedata.ifno" }
idv = { type = "integer", tagged = false, index = true, pk = { scope = "ifno" } }
iconr = { type = "integer", tagged = false, index = true, fk = "packagedata.ifno" }
cprior = { type = "string", tagged = false }
```

```text
4 1 10 FRACTION
7 1 12 FRACTION
```

References to other components are not encoded as field `fk`s; `[roles]` records role-based keys (`mover_provider`, `mover_receiver`, `bound`, `layer_array_bound`), and each consumer checks the references (see [Rules](#rules)).

### Observations

Each entry in `[observations]` is an untagged field describing the ID (and optional ID2) tokens that follow the observation type in a `utl-obs` file. For example, a `chd` observation is identified by a cell or, when the package's `boundnames` option is set, by a boundary name:

```toml
[observations.chd]
type = "union"

[observations.chd.arms.cellid]
type = "cellid"
tagged = false

[observations.chd.arms.boundname]
type = "string"
when = "boundnames"
tagged = false
```

### Roles

A role is a cross-component interface, used when one component can refer to another of one of several types. There are four primary cases:

| Role | Purpose |
|---|---|
| `mover_provider` | Packages supplying water, mass, or energy to a mover package. |
| `mover_receiver` | Advanced packages receiving diverted water, mass, or energy from a mover package. |
| `bound` | Packages exposing an index referenced by `utl-spc`. |
| `layer_array_bound` | Layer-array packages (`gwf-rcha`, `gwf-evta`) paired with array-based `utl-spca`. |

Components may declare a `[roles]` section, keyed by role name. Each inline table must have exactly one source attribute (`path`, `bound`, or `kind`) and an optional `when` attribute. Without `when`, the table may be written as a shorthand string:

- `"block.field"`, short for `{path = "block.field"}`: a local primary-key column (e.g., `"packagedata.ifno"`, `"outlets.outletno"`).
- `"<=dim"`, short for `{bound = "dim"}`: 1-based positional indices from `1` to `dim` (e.g., `"<=maxbound"`, `"<=nlakeconn"`, `"<=ngwfnodes"`).
- `"ncpl"`, short for `{kind = "ncpl"}`: cell-column alignment for layer-array packages (`gwf-rcha`, `gwf-evta`).

The `when`: `string | null` (default `null`) attribute names an option in the component's `options` block that must be set for the component to fulfill the role. Mover roles, for example, are fulfilled `when = "mover"`.

```toml
[roles]
bound = "<=maxbound"
mover_provider = { bound = "maxbound", when = "mover" }
```

### Rules

MODFLOW 6 has many other constraints and rules, many of which involve more than one component. For example:

- an exchange's models must exist and have the right types
- a mover's providers and receivers must be packages with `MOVER` set
- SSM must name valid packages of the flow model
- an observation must use a type and ID form its target supports

The specification does not state rules like these. Consumers of the spec must check constraints like these themselves. MODFLOW 6, for instance, checks them all during input loading.

Some columns also have a meaning that the specification does not encode:

- In a name file, the `pk` column in a model's or package's row is the name of that model or package.
- In SSM, `pname` names a package of the flow model.

The specification supplies the data such checks read: the solution and discretization types on each model, the roles each component implements (`[roles]`), local `pk` and `fk` columns, `File.columns`, and `[observations]` forms.

## Runtime memory

A component's `[runtime_dims]` and `[memory]` tables specify variables exposed through the MODFLOW 6 Memory Manager and BMI.

Both use `set_in`, which names the point in a simulation where MODFLOW 6 sets a value:

| Hook | Name | When |
|---|---|---|
| `"ar"` | Allocate and Read | Once, during initialization |
| `"mc"` | Map Connections | Once, during solution initialization |
| `"rp"` | Read and Prepare | At the start of each stress period |
| `"ad"` | Advance | At the start of each time step |
| `"fc"` | Formulate | Every solver iteration |
| `"ca"` | Calculate | During the linear solve |
| `"cq"` | Calculate Flows | After convergence |

### Runtime dimensions

Each entry in `[runtime_dims]` declares a dimension established when MODFLOW 6 runs. Runtime dimensions can be used in memory shapes, never in input-file shapes.

| Attribute | Type | Default | Description |
|---|---|---|---|
| `set_in` | string | required | Hook where the dimension is first established. |
| `scope` | string | `"component"` | Which components can use the dimension: `"component"`, `"model"`, or `"simulation"`. |

```toml
# gwf-chd
[runtime_dims]
nbound = { set_in = "rp" }
ncolbnd = { set_in = "ar" }
```

### Memory variable attributes

Each entry in `[memory]` is a scalar or an array.

| Attribute | Type | Default | Description |
|---|---|---|---|
| `type` | string | required | `"integer"`, `"double"`, `"string"`, or `"logical"` for a scalar, `"array"` for an array. |
| `dtype` | string | required | Arrays only. `"integer"`, `"double"`, `"string"`, or `"logical"`. |
| `shape` | list of strings | `[]` | Arrays only. Names of dimensions or runtime dimensions. |
| `set_in` | string or list | `null` | Hook or hooks where MODFLOW 6 overwrites the variable. |
| `settable` | bool | `false` | Whether the variable is a physical or numerical parameter that is safe to modify via BMI/API. Must be `false` for variables set in `"fc"` or `"cq"`, or read from a `layout` or `directive` option. |
| `logical_source` | string or list | `null` | The logical attribute, or list of columns, that the variable represents. |
| `file_source` | string or list | `null` | The input field or fields the variable is loaded from, if loaded directly from input. |
| `encoding_flags` | list of strings | `null` | `layout` or `mixed` options that change the units or interpretation of the stored values. |
| `description` | string | `null` | API usage notes. |
| `output` | bool | `null` | Registers the variable in BMI `get_output_var_names()`. |
| `budget` | string | `null` | Budget file term name, such as `"WEL"` or `"FLOW-JA-FACE"`. |
| `obs_type` | string | `null` | Corresponding `utl-obs` observation type, such as `"HEAD"`. |

For example, `gwf-npf`'s `k22` is read from the input field of the same name. If the `k22overk` option is set, it holds a ratio to K instead of a conductivity:

```toml
# gwf-npf
[memory.k22]
type = "array"
dtype = "double"
shape = ["nodes"]
set_in = "ar"
settable = true
logical_source = "k22"
file_source = "k22"
encoding_flags = ["k22overk"]
```

## Recipes

### Option with a value

A tagged scalar in the `options` block:

```toml
# gwf-sfr
[blocks.options.fields]
maximum_iterations = { type = "integer", optional = true, label = "logical" }
```

```text
MAXIMUM_ITERATIONS 100
```

### Input file option

A record holding a keyword and an untagged file. If the line may be repeated, make it the item of a list:

```toml
# gwf-chd
[blocks.options.fields.obs_filerecord]
type = "record"
optional = true
label = "directive"

[blocks.options.fields.obs_filerecord.fields]
obs6 = { type = "keyword" }
obs6_filename = { type = "file", tagged = false, direction = "in", component = "utl-obs" }

[blocks.options.fields.ts_filerecord]
type = "list"
optional = true
label = "logical"

[blocks.options.fields.ts_filerecord.item]
type = "record"

[blocks.options.fields.ts_filerecord.item.fields]
ts6 = { type = "keyword" }
ts6_filename = { type = "file", tagged = false, direction = "in", component = "utl-ts" }
```

```text
OBS6 FILEIN model.chd.obs
TS6 FILEIN tides.ts
TS6 FILEIN river.ts
```

### Output file option

The same, with `direction = "out"` and no `component`:

```toml
# gwf-oc
[blocks.options.fields.budget_filerecord]
type = "record"
optional = true
label = "directive"

[blocks.options.fields.budget_filerecord.fields]
budget = { type = "keyword" }
budgetfile = { type = "file", tagged = false, direction = "out" }
```

```text
BUDGET FILEOUT model.cbc
```

### Grid array

A tagged array shaped by the grid. Packages other than the discretization usually use `nodes`, which is defined for every grid type:

```toml
# gwf-npf
[blocks.griddata.fields.k]
type = "array"
dtype = "double"
shape = ["nodes"]
layered = true
netcdf = true
```

```text
BEGIN GRIDDATA
  K LAYERED
    CONSTANT 1.0
    CONSTANT 0.1
END GRIDDATA
```

### Auxiliary and boundname columns

Optional columns at the end of a list item. The number of auxiliary columns is the length of the `auxiliary` option, and `boundname` depends on the `boundnames` option:

```toml
# gwf-chd
[dims]
auxiliary = { value = "len(auxiliary)" }

[blocks.options.fields]
auxiliary = { type = "array", dtype = "string", optional = true, label = "logical" }
boundnames = { type = "keyword", optional = true, label = "logical" }

[blocks.period.fields.stress_period_data.item.fields]
cellid = { type = "cellid", tagged = false }
head = { type = "double", tagged = false, time_series = true }
aux = { type = "array", dtype = "double", shape = ["auxiliary"], tagged = false, optional = true, time_series = true }
boundname = { type = "string", tagged = false, optional = true, when = "boundnames" }
```

```text
BEGIN OPTIONS
  AUXILIARY concentration temperature
  BOUNDNAMES
END OPTIONS

BEGIN PERIOD 1
  1 1 1 10.0 35.0 20.0 upstream
END PERIOD
```

### Tables that refer to each other

One list numbers its rows with a `pk`, and others refer to them with an `fk`. Here each reach's number of connections, `ncon`, is a column of `packagedata`, and sizes the array of connected reaches in `connectiondata`:

```toml
# gwf-sfr
[blocks.packagedata.fields.packagedata.item.fields]
ifno = { type = "integer", tagged = false, index = true, pk = true }
ncon = { type = "integer", tagged = false }

[blocks.connectiondata.fields.connectiondata]
type = "list"
shape = ["nreaches"]

[blocks.connectiondata.fields.connectiondata.item]
type = "record"

[blocks.connectiondata.fields.connectiondata.item.fields]
ifno = { type = "integer", tagged = false, index = true, fk = "packagedata.ifno" }

[blocks.connectiondata.fields.connectiondata.item.fields.ic]
type = "array"
dtype = "integer"
shape = ["packagedata.ncon(ifno)"]
tagged = false
optional = true
index = "signed"
fk = "packagedata.ifno"
```

If reach 1 has one connection and reach 2 has two:

```text
BEGIN CONNECTIONDATA
  1 -2
  2 1 -3
END CONNECTIONDATA
```

When the size is a column in the same row, name the column. DISV gives each cell's vertex count, then its vertices:

```toml
# gwf-disv
[blocks.cell2d.fields.cell2d.item.fields]
icell2d = { type = "integer", tagged = false, index = true, pk = true }
xc = { type = "double", tagged = false }
yc = { type = "double", tagged = false }
ncvert = { type = "integer", tagged = false }
icvert = { type = "array", dtype = "integer", shape = ["ncvert"], tagged = false, index = true }
```

```text
1 0.25 0.75 4 1 2 5 4
```

### Period settings

In advanced packages, each line of the period block gives a row number, then one setting. The settings are arms of a union, and `persistence = "per_setting"` keeps earlier settings that are not given again:

```toml
# gwf-sfr
[blocks.period.header]
field = { name = "iper", type = "integer", tagged = false, index = true }
persistence = "per_setting"

[blocks.period.fields.stress_period_data]
type = "list"

[blocks.period.fields.stress_period_data.item]
name = "perioddata"
type = "record"

[blocks.period.fields.stress_period_data.item.fields]
ifno = { type = "integer", tagged = false, index = true, fk = "packagedata.ifno" }

[blocks.period.fields.stress_period_data.item.fields.sfrsetting]
type = "union"

[blocks.period.fields.stress_period_data.item.fields.sfrsetting.arms]
status = { type = "string" }
inflow = { type = "double", time_series = true }
rainfall = { type = "double", time_series = true }

[blocks.period.fields.stress_period_data.item.fields.sfrsetting.arms.diversionrecord]
type = "record"

[blocks.period.fields.stress_period_data.item.fields.sfrsetting.arms.diversionrecord.fields]
diversion = { type = "keyword" }
idv = { type = "integer", tagged = false, index = true, fk = { path = "diversions.idv", scope = "ifno" } }
divflow = { type = "double", tagged = false, time_series = true }
```

```text
BEGIN PERIOD 1
  1 INFLOW 25.0
  4 DIVERSION 1 10.0
  5 STATUS INACTIVE
END PERIOD
```

### Array-based period data

The period block holds arrays, each replaced only when given again. Auxiliary arrays are introduced by their own names, which come from the `auxiliary` option, so the keyword is `dynamic`:

```toml
# gwf-rcha
[blocks.options.fields]
auxiliary = { type = "array", dtype = "string", optional = true, label = "logical" }

[blocks.period.header]
field = { name = "iper", type = "integer", tagged = false, index = true }
persistence = "per_array"

[blocks.period.fields.recharge]
type = "array"
dtype = "double"
shape = ["ncpl"]
time_series = true
netcdf = true

[blocks.period.fields.aux]
type = "list"
shape = ["<=auxiliary"]
optional = true

[blocks.period.fields.aux.item]
type = "record"

[blocks.period.fields.aux.item.fields]
auxname = { type = "string", tagged = false, dynamic = true, fk = "options.auxiliary" }
aux = { type = "array", dtype = "double", shape = ["ncpl"], tagged = false, time_series = true, netcdf = true }
```

```text
BEGIN OPTIONS
  AUXILIARY concentration
  READASARRAYS
END OPTIONS

BEGIN PERIOD 1
  RECHARGE
    CONSTANT 0.004
  concentration
    CONSTANT 35.0
END PERIOD
```
