-- MODFLOW 6 relational constraints (SQLite STRICT tables and views).
--
-- Static catalog tables (`model_type_spec`, `model_dis_type`, `exchange_type_spec`,
-- `role_impl`, `obs_form`, `apt_component`) are seeded from `logical/` and
-- `formats/mf6_files/` by `modflow_devtools.spec.logical.constraints`.
-- Each violation view (`err_*` or `warn_*`) is paired directly with its
-- `rule_meta` registration.
--
-- Loader conventions for dynamic instance tables:
--   - All TEXT columns use COLLATE NOCASE to match MF6 case-insensitive identifiers.
--   - Omitted package names in MF6 name files default to `<FTYPE>-<N>` (e.g. `MAW-1`).
--   - Model-level options are stored in `pkg_option` with `owner = name = <model>`.
--     In `gwf-nam`, `NEWTON [UNDER_RELAXATION]` is modeled as record `newtonoptions`
--     in `mf6_files`; emit `option = 'newton'`, `value = 'true'` when NEWTON is active.
--   - `role_key` only needs explicit 1-based primary keys for `source_kind = 'path'`
--     roles (`packagedata.ifno`, `outlets.outletno`). Roles with `source_kind = 'bound'`
--     are range-checked directly against `pkg_dim` using `role_impl.bound_dim`.


-- ============================================================================
-- 0. Rule metadata and static catalog tables
-- ============================================================================

-- Registry of violation views with severity ('error' or 'warning'), category, and message template.
CREATE TABLE rule_meta (
    name     TEXT COLLATE NOCASE NOT NULL PRIMARY KEY,
    severity TEXT COLLATE NOCASE NOT NULL CHECK (severity IN ('error', 'warning')),
    kind     TEXT COLLATE NOCASE NOT NULL,
    message  TEXT NOT NULL
) STRICT;

-- Model component metadata from simulation.toml: required solution type and dependent variable.
CREATE TABLE model_type_spec (
    model_type         TEXT COLLATE NOCASE NOT NULL PRIMARY KEY,
    solution_type      TEXT COLLATE NOCASE NOT NULL,
    dependent_variable TEXT COLLATE NOCASE NOT NULL
) STRICT;

-- Allowed discretization package component types for each model type (from simulation.toml).
CREATE TABLE model_dis_type (
    model_type TEXT COLLATE NOCASE NOT NULL,
    dis_type   TEXT COLLATE NOCASE NOT NULL,
    PRIMARY KEY (model_type, dis_type)
) STRICT;

-- Expected endpoint model types (`model1_type`, `model2_type`) for each exchange component type.
CREATE TABLE exchange_type_spec (
    exchange_type TEXT COLLATE NOCASE NOT NULL PRIMARY KEY,
    model1_type   TEXT COLLATE NOCASE NOT NULL,
    model2_type   TEXT COLLATE NOCASE NOT NULL
) STRICT;

-- Cross-component role implementations from roles.toml (gating option, key source, and bound dim).
CREATE TABLE role_impl (
    role        TEXT COLLATE NOCASE NOT NULL,
    component   TEXT COLLATE NOCASE NOT NULL,
    key_kind    TEXT COLLATE NOCASE NOT NULL,
    gate_option TEXT COLLATE NOCASE NOT NULL,
    source_kind TEXT COLLATE NOCASE NOT NULL,
    bound_dim   TEXT COLLATE NOCASE NOT NULL,
    PRIMARY KEY (role, component)
) STRICT;

-- Valid observation (component, obstype, id_kind, id2_kind) forms from mf6_files [observations].
CREATE TABLE obs_form (
    component        TEXT COLLATE NOCASE NOT NULL,
    obstype          TEXT COLLATE NOCASE NOT NULL,
    id_kind          TEXT COLLATE NOCASE NOT NULL,
    id2_kind         TEXT COLLATE NOCASE NOT NULL,
    needs_boundnames INTEGER NOT NULL CHECK (needs_boundnames IN (0, 1)),
    PRIMARY KEY (component, obstype, id_kind, id2_kind, needs_boundnames)
) STRICT;

-- Advanced transport package types (LKT/SFT/MWT/UZT, LKE/SFE/MWE/UZE) and their paired GWF type.
CREATE TABLE apt_component (
    package_type TEXT COLLATE NOCASE NOT NULL PRIMARY KEY,
    flow_type    TEXT COLLATE NOCASE NOT NULL
) STRICT;


-- ============================================================================
-- 1. Simulation instance tables (dynamic EDB)
-- ============================================================================

-- Stress periods declared in TDIS (1-based `iper`, length `perlen`, and step count `nstp`).
CREATE TABLE tdis_period (
    iper   INTEGER NOT NULL,
    perlen REAL NOT NULL,
    nstp   INTEGER NOT NULL
) STRICT;

-- Hydrologic models declared in sim-nam with model component type and discretization grid type.
CREATE TABLE model (
    name       TEXT COLLATE NOCASE NOT NULL,
    model_type TEXT COLLATE NOCASE NOT NULL,
    grid_type  TEXT COLLATE NOCASE NOT NULL
) STRICT;

-- Model-to-model exchanges declared in sim-nam with their two endpoint model names.
CREATE TABLE exchange (
    id            TEXT COLLATE NOCASE NOT NULL,
    exchange_type TEXT COLLATE NOCASE NOT NULL,
    model1        TEXT COLLATE NOCASE NOT NULL,
    model2        TEXT COLLATE NOCASE NOT NULL
) STRICT;

-- Numerical solutions declared in sim-nam with solution type and outer iteration limit.
CREATE TABLE solution (
    id            TEXT COLLATE NOCASE NOT NULL,
    solution_type TEXT COLLATE NOCASE NOT NULL,
    mxiter        INTEGER NOT NULL
) STRICT;

-- Assignment of models to numerical solutions from sim-nam SOLUTIONGROUP blocks.
CREATE TABLE solution_model (
    solution TEXT COLLATE NOCASE NOT NULL,
    model    TEXT COLLATE NOCASE NOT NULL
) STRICT;

-- Packages attached to an owner (simulation, model, or exchange) with package name and component type.
CREATE TABLE package (
    owner        TEXT COLLATE NOCASE NOT NULL,
    name         TEXT COLLATE NOCASE NOT NULL,
    package_type TEXT COLLATE NOCASE NOT NULL
) STRICT;

-- SPC and SPCA utility packages attached to a transport model's SSM package.
CREATE TABLE spc (
    id           TEXT COLLATE NOCASE NOT NULL,
    ssm          TEXT COLLATE NOCASE NOT NULL,
    owner_model  TEXT COLLATE NOCASE NOT NULL,
    spc_type     TEXT COLLATE NOCASE NOT NULL,
    flow_package TEXT COLLATE NOCASE NOT NULL,
    mixed        INTEGER NOT NULL CHECK (mixed IN (0, 1)),
    maxbound     INTEGER NOT NULL
) STRICT;

-- Active options on packages and models (model options use `owner = name = <model>`).
CREATE TABLE pkg_option (
    owner  TEXT COLLATE NOCASE NOT NULL,
    name   TEXT COLLATE NOCASE NOT NULL,
    option TEXT COLLATE NOCASE NOT NULL,
    value  TEXT COLLATE NOCASE NOT NULL
) STRICT;

-- Declared integer dimensions on packages (such as `maxbound`, `nlakeconn`, or `ngwfnodes`).
CREATE TABLE pkg_dim (
    owner TEXT COLLATE NOCASE NOT NULL,
    name  TEXT COLLATE NOCASE NOT NULL,
    dim   TEXT COLLATE NOCASE NOT NULL,
    value INTEGER NOT NULL
) STRICT;

-- Auxiliary variable names declared via the AUXILIARY option on a package.
CREATE TABLE pkg_aux (
    owner   TEXT COLLATE NOCASE NOT NULL,
    name    TEXT COLLATE NOCASE NOT NULL,
    auxname TEXT COLLATE NOCASE NOT NULL
) STRICT;

-- Boundnames defined on a package with BOUNDNAMES enabled.
CREATE TABLE pkg_boundname (
    owner     TEXT COLLATE NOCASE NOT NULL,
    name      TEXT COLLATE NOCASE NOT NULL,
    boundname TEXT COLLATE NOCASE NOT NULL
) STRICT;

-- Explicit 1-based primary keys exposed by packages implementing path-based roles (e.g. ifno, outletno).
CREATE TABLE role_key (
    owner   TEXT COLLATE NOCASE NOT NULL,
    package TEXT COLLATE NOCASE NOT NULL,
    role    TEXT COLLATE NOCASE NOT NULL,
    key_id  INTEGER NOT NULL
) STRICT;

-- Packages registered in a Mover (gwf-mvr) PACKAGES block.
CREATE TABLE mvr_pkg (
    mvr_owner TEXT COLLATE NOCASE NOT NULL,
    mvr       TEXT COLLATE NOCASE NOT NULL,
    mname     TEXT COLLATE NOCASE NOT NULL,
    pname     TEXT COLLATE NOCASE NOT NULL
) STRICT;

-- Provider-to-receiver transfer rows in a Mover (gwf-mvr) PERIOD block.
CREATE TABLE mvr_period (
    mvr_owner TEXT COLLATE NOCASE NOT NULL,
    mvr       TEXT COLLATE NOCASE NOT NULL,
    iper      INTEGER NOT NULL,
    mname1    TEXT COLLATE NOCASE NOT NULL,
    pname1    TEXT COLLATE NOCASE NOT NULL,
    id1       INTEGER NOT NULL,
    mname2    TEXT COLLATE NOCASE NOT NULL,
    pname2    TEXT COLLATE NOCASE NOT NULL,
    id2       INTEGER NOT NULL
) STRICT;

-- Flow-package auxiliary source entries in an SSM SOURCES block.
CREATE TABLE ssm_source (
    model   TEXT COLLATE NOCASE NOT NULL,
    ssm     TEXT COLLATE NOCASE NOT NULL,
    pname   TEXT COLLATE NOCASE NOT NULL,
    srctype TEXT COLLATE NOCASE NOT NULL,
    auxname TEXT COLLATE NOCASE NOT NULL
) STRICT;

-- Flow-package SPC/SPCA file bindings in an SSM FILEINPUT block.
CREATE TABLE ssm_fileinput (
    model TEXT COLLATE NOCASE NOT NULL,
    ssm   TEXT COLLATE NOCASE NOT NULL,
    pname TEXT COLLATE NOCASE NOT NULL,
    spc   TEXT COLLATE NOCASE NOT NULL
) STRICT;

-- Per-period boundary index rows (`bndno`) referenced inside a list-based SPC file.
CREATE TABLE spc_entry (
    spc   TEXT COLLATE NOCASE NOT NULL,
    iper  INTEGER NOT NULL,
    bndno INTEGER NOT NULL
) STRICT;

-- Model-to-partition assignments declared in an HPC (utl-hpc) file.
CREATE TABLE hpc_partition (
    hpc   TEXT COLLATE NOCASE NOT NULL,
    mname TEXT COLLATE NOCASE NOT NULL
) STRICT;

-- Cross-section ID (`idcxs`) references from a package to a model's CXS package.
CREATE TABLE cxs_ref (
    model TEXT COLLATE NOCASE NOT NULL,
    pkg   TEXT COLLATE NOCASE NOT NULL,
    idcxs INTEGER NOT NULL
) STRICT;

-- Cross-section IDs (`ifno`) defined in a model's CXS package.
CREATE TABLE cxs_section (
    model TEXT COLLATE NOCASE NOT NULL,
    ifno  INTEGER NOT NULL
) STRICT;

-- Observation requests in `utl-obs` CONTINUOUS blocks, normalized with ID slot kinds and values.
CREATE TABLE obs_entry (
    target_owner TEXT COLLATE NOCASE NOT NULL,
    target       TEXT COLLATE NOCASE NOT NULL,
    target_type  TEXT COLLATE NOCASE NOT NULL,
    obstype      TEXT COLLATE NOCASE NOT NULL,
    id_kind      TEXT COLLATE NOCASE NOT NULL,
    id_text      TEXT COLLATE NOCASE NOT NULL,
    id2_kind     TEXT COLLATE NOCASE NOT NULL,
    id2_text     TEXT COLLATE NOCASE NOT NULL
) STRICT;

-- Discretization grid dimensions for each model (unused dimensions set to 0).
CREATE TABLE model_grid_dim (
    model TEXT COLLATE NOCASE NOT NULL,
    nlay  INTEGER NOT NULL,
    nrow  INTEGER NOT NULL,
    ncol  INTEGER NOT NULL,
    ncpl  INTEGER NOT NULL,
    nodes INTEGER NOT NULL
) STRICT;

-- Directed reach connections in an SFR CONNECTIONDATA block (`direction` is 'upstream' or 'downstream').
CREATE TABLE sfr_conn (
    model     TEXT COLLATE NOCASE NOT NULL,
    pkg       TEXT COLLATE NOCASE NOT NULL,
    ifno      INTEGER NOT NULL,
    target    INTEGER NOT NULL,
    direction TEXT COLLATE NOCASE NOT NULL
) STRICT;

CREATE INDEX idx_model_name ON model (name);
CREATE INDEX idx_package_owner_name ON package (owner, name);
CREATE INDEX idx_package_owner_type ON package (owner, package_type);
CREATE INDEX idx_pkg_option_lookup ON pkg_option (owner, name, option);
CREATE INDEX idx_pkg_dim_lookup ON pkg_dim (owner, name, dim);
CREATE INDEX idx_pkg_aux_lookup ON pkg_aux (owner, name, auxname);
CREATE INDEX idx_pkg_boundname_lookup ON pkg_boundname (owner, name, boundname);
CREATE INDEX idx_role_key_lookup ON role_key (owner, package, role, key_id);
CREATE INDEX idx_solution_model_model ON solution_model (model, solution);
CREATE INDEX idx_sfr_conn_lookup ON sfr_conn (model, pkg, direction, ifno, target);


-- ============================================================================
-- 2. Derived graph relations
-- ============================================================================

-- Transport model `tm` paired with flow model `fm` via a flow-transport exchange.
CREATE VIEW flow_model AS
SELECT DISTINCT model2 AS tm, model1 AS fm
FROM exchange
WHERE exchange_type IN ('exg-gwfgwt', 'exg-gwfgwe');

-- Either endpoint model of an exchange.
CREATE VIEW exchange_model AS
SELECT id AS exg, model1 AS m FROM exchange
UNION
SELECT id AS exg, model2 AS m FROM exchange;

-- Models visible to a Mover (MVR) package: its owning model, or both models of its owning exchange.
CREATE VIEW mvr_model AS
SELECT name AS mvr_owner, name AS m FROM model
UNION
SELECT exg AS mvr_owner, m FROM exchange_model;

-- Role membership: component implements role in roles.toml and satisfies its gate option (if any).
CREATE VIEW plays_role AS
SELECT DISTINCT pkg.owner, pkg.name AS p, ri.role
FROM package AS pkg
JOIN role_impl AS ri
  ON ri.component = pkg.package_type
WHERE ri.gate_option = ''
   OR EXISTS (
       SELECT 1 FROM pkg_option AS opt
       WHERE opt.owner = pkg.owner
         AND opt.name = pkg.name
         AND opt.option = ri.gate_option
         AND opt.value = 'true'
   );

-- Package `p` in model `m` has MOVER enabled and plays a mover provider or receiver role.
CREATE VIEW mover_enabled AS
SELECT DISTINCT owner AS m, p
FROM plays_role
WHERE role IN ('mover_provider', 'mover_receiver');

-- Advanced transport package (LKT/SFT/MWT/UZT, LKE/SFE/MWE/UZE) target flow package name.
CREATE VIEW apt_target_flow_pkg AS
SELECT DISTINCT
    pkg.owner AS tm,
    pkg.name AS p,
    pkg.package_type AS ptype,
    COALESCE(opt.value, pkg.name) AS fp
FROM package AS pkg
JOIN apt_component AS apt
  ON apt.package_type = pkg.package_type
LEFT JOIN pkg_option AS opt
  ON opt.owner = pkg.owner
 AND opt.name = pkg.name
 AND opt.option = 'flow_package_name';

-- Flow package `fp` in transport model `tm` is paired with an advanced transport package.
CREATE VIEW apt_paired AS
SELECT DISTINCT tm, fp
FROM apt_target_flow_pkg;

-- Models assigned to at least one numerical solution.
CREATE VIEW model_in_solution AS
SELECT DISTINCT model AS m
FROM solution_model;

-- Pairs of models assigned to the same numerical solution.
CREATE VIEW same_solution AS
SELECT DISTINCT s1.model AS m1, s2.model AS m2
FROM solution_model AS s1
JOIN solution_model AS s2
  ON s1.solution = s2.solution;

-- Models that include a discretization package allowed for their model type.
CREATE VIEW model_has_dis AS
SELECT DISTINCT m.name AS m
FROM model AS m
JOIN package AS pkg
  ON pkg.owner = m.name
JOIN model_dis_type AS dt
  ON dt.model_type = m.model_type
 AND dt.dis_type = pkg.package_type;

-- Pairs of models whose discretization grid dimensions match exactly.
CREATE VIEW grids_match AS
SELECT DISTINCT g1.model AS m1, g2.model AS m2
FROM model_grid_dim AS g1
JOIN model_grid_dim AS g2
  ON g1.nlay = g2.nlay
 AND g1.nrow = g2.nrow
 AND g1.ncol = g2.ncol
 AND g1.ncpl = g2.ncpl
 AND g1.nodes = g2.nodes;

-- Flow models with an active Mover (gwf-mvr), either owned directly or on a GWF-GWF exchange.
CREATE VIEW model_has_mover AS
SELECT owner AS fm FROM package WHERE package_type = 'gwf-mvr'
UNION
SELECT e.model1 AS fm
FROM exchange AS e
JOIN package AS p ON p.owner = e.id AND p.package_type = 'gwf-mvr'
WHERE e.exchange_type = 'exg-gwfgwf'
UNION
SELECT e.model2 AS fm
FROM exchange AS e
JOIN package AS p ON p.owner = e.id AND p.package_type = 'gwf-mvr'
WHERE e.exchange_type = 'exg-gwfgwf';

-- Transport models that include a mover transport package (gwt-mvt or gwe-mve).
CREATE VIEW model_has_mvt AS
SELECT DISTINCT owner AS tm
FROM package
WHERE package_type IN ('gwt-mvt', 'gwe-mve');

-- Component types that define at least one observation form in `obs_form`.
CREATE VIEW obs_component AS
SELECT DISTINCT component AS comp_type
FROM obs_form;

-- Valid (component type, observation type) pairs defined in `obs_form`.
CREATE VIEW obs_type_exists AS
SELECT DISTINCT component AS comp_type, obstype
FROM obs_form;

-- Transitive reachability along downstream SFR reach connections.
CREATE VIEW sfr_reaches AS
WITH RECURSIVE reach(m, p, a, b) AS (
    SELECT model, pkg, ifno, target
    FROM sfr_conn
    WHERE direction = 'downstream'
    UNION
    SELECT r.m, r.p, r.a, c.target
    FROM reach AS r
    JOIN sfr_conn AS c
      ON c.model = r.m
     AND c.pkg = r.p
     AND c.ifno = r.b
    WHERE c.direction = 'downstream'
)
SELECT m, p, a, b FROM reach;


-- ============================================================================
-- 3. Simulation graph: exchanges, solutions, HPC partitions, and CXS references
-- ============================================================================

-- Exchange endpoint model does not exist in the simulation.
CREATE VIEW err_exchange_unknown_model AS
SELECT DISTINCT em.exg, em.m
FROM exchange_model AS em
WHERE NOT EXISTS (
    SELECT 1 FROM model AS md WHERE md.name = em.m
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_exchange_unknown_model', 'error', 'reference',
    'Exchange {exg} references unknown model {m}'
);

-- Exchange endpoint model has a model type that does not match the exchange type's expected endpoint.
CREATE VIEW err_exchange_model_type AS
SELECT DISTINCT
    e.id AS exg,
    e.exchange_type AS etype,
    e.model1 AS m,
    md.model_type AS actual,
    spec.model1_type AS expected
FROM exchange AS e
JOIN model AS md ON md.name = e.model1
JOIN exchange_type_spec AS spec ON spec.exchange_type = e.exchange_type
WHERE md.model_type != spec.model1_type
UNION
SELECT DISTINCT
    e.id AS exg,
    e.exchange_type AS etype,
    e.model2 AS m,
    md.model_type AS actual,
    spec.model2_type AS expected
FROM exchange AS e
JOIN model AS md ON md.name = e.model2
JOIN exchange_type_spec AS spec ON spec.exchange_type = e.exchange_type
WHERE md.model_type != spec.model2_type;

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_exchange_model_type', 'error', 'reference',
    'Exchange {exg} ({etype}) expects model type {expected}, got {m} ({actual})'
);

-- Solution assigns a model name that does not exist in the simulation.
CREATE VIEW err_solution_unknown_model AS
SELECT DISTINCT sm.solution AS sln, sm.model AS m
FROM solution_model AS sm
WHERE NOT EXISTS (
    SELECT 1 FROM model AS md WHERE md.name = sm.model
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_solution_unknown_model', 'error', 'reference',
    'Solution {sln} references unknown model {m}'
);

-- Model is not assigned to any numerical solution in sim-nam.
CREATE VIEW err_model_unassigned_solution AS
SELECT DISTINCT md.name AS m
FROM model AS md
WHERE NOT EXISTS (
    SELECT 1 FROM model_in_solution AS ms WHERE ms.m = md.name
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_model_unassigned_solution', 'error', 'co_occurrence',
    'Model {m} is not assigned to any solution'
);

-- Model is assigned to a solution whose type does not match its required solution type (IMS vs. EMS).
CREATE VIEW err_solution_type_mismatch AS
SELECT DISTINCT
    sm.solution AS sln,
    s.solution_type AS actual,
    sm.model AS m,
    md.model_type AS mtype,
    spec.solution_type AS expected
FROM solution_model AS sm
JOIN solution AS s ON s.id = sm.solution
JOIN model AS md ON md.name = sm.model
JOIN model_type_spec AS spec ON spec.model_type = md.model_type
WHERE spec.solution_type != ''
  AND s.solution_type != spec.solution_type;

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_solution_type_mismatch', 'error', 'co_occurrence',
    'Model {m} ({mtype}) requires solution type {expected}, but is assigned to {sln} ({actual})'
);

-- HPC partition entry references a model that does not exist in the simulation.
CREATE VIEW err_hpc_unknown_model AS
SELECT DISTINCT h.hpc, h.mname AS m
FROM hpc_partition AS h
WHERE NOT EXISTS (
    SELECT 1 FROM model AS md WHERE md.name = h.mname
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_hpc_unknown_model', 'error', 'reference',
    'HPC partition in {hpc} references unknown model {m}'
);

-- Package references a cross-section ID (`idcxs`) not defined in the model's CXS package.
CREATE VIEW err_cxs_unknown_section AS
SELECT DISTINCT r.model AS m, r.pkg, r.idcxs
FROM cxs_ref AS r
WHERE NOT EXISTS (
    SELECT 1 FROM cxs_section AS s
    WHERE s.model = r.model AND s.ifno = r.idcxs
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_cxs_unknown_section', 'error', 'reference',
    'Package {pkg} in model {m} references unknown cross-section idcxs={idcxs}'
);


-- ============================================================================
-- 4. Mover (gwf-mvr): model visibility, roles, keys, self-move, MODELNAMES
-- ============================================================================

-- MVR PACKAGES block names a model outside the mover's owning model or exchange endpoints.
CREATE VIEW err_mvr_invalid_model AS
SELECT DISTINCT mp.mvr_owner, mp.mvr, mp.mname AS m
FROM mvr_pkg AS mp
WHERE NOT EXISTS (
    SELECT 1 FROM mvr_model AS mm
    WHERE mm.mvr_owner = mp.mvr_owner AND mm.m = mp.mname
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_mvr_invalid_model', 'error', 'reference',
    'MVR {mvr} (owner {mvr_owner}) references model {m} outside its binding scope'
);

-- MVR PACKAGES block names a package that does not exist in the referenced model.
CREATE VIEW err_mvr_unknown_package AS
SELECT DISTINCT mp.mvr_owner, mp.mvr, mp.mname AS m, mp.pname AS p
FROM mvr_pkg AS mp
JOIN mvr_model AS mm
  ON mm.mvr_owner = mp.mvr_owner AND mm.m = mp.mname
WHERE NOT EXISTS (
    SELECT 1 FROM package AS pkg
    WHERE pkg.owner = mp.mname AND pkg.name = mp.pname
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_mvr_unknown_package', 'error', 'reference',
    'MVR {mvr} (owner {mvr_owner}) references unknown package {p} in model {m}'
);

-- MVR PACKAGES block names an existing package that does not have MOVER enabled on a mover role.
CREATE VIEW err_mvr_not_mover AS
SELECT DISTINCT mp.mvr_owner, mp.mvr, mp.mname AS m, mp.pname AS p
FROM mvr_pkg AS mp
JOIN package AS pkg
  ON pkg.owner = mp.mname AND pkg.name = mp.pname
WHERE NOT EXISTS (
    SELECT 1 FROM mover_enabled AS me
    WHERE me.m = mp.mname AND me.p = mp.pname
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_mvr_not_mover', 'error', 'reference',
    'MVR {mvr} (owner {mvr_owner}) references package {p} in model {m} without MOVER enabled'
);

-- MVR PERIOD row references a provider or receiver model outside the mover's binding scope.
CREATE VIEW err_mvr_period_invalid_model AS
SELECT DISTINCT mp.mvr_owner, mp.mvr, mp.iper, mp.mname1 AS m
FROM mvr_period AS mp
WHERE NOT EXISTS (
    SELECT 1 FROM mvr_model AS mm
    WHERE mm.mvr_owner = mp.mvr_owner AND mm.m = mp.mname1
)
UNION
SELECT DISTINCT mp.mvr_owner, mp.mvr, mp.iper, mp.mname2 AS m
FROM mvr_period AS mp
WHERE NOT EXISTS (
    SELECT 1 FROM mvr_model AS mm
    WHERE mm.mvr_owner = mp.mvr_owner AND mm.m = mp.mname2
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_mvr_period_invalid_model', 'error', 'reference',
    'MVR {mvr} period {iper}: model {m} is outside binding scope of {mvr_owner}'
);

-- MVR PERIOD provider package does not implement the `mover_provider` role with MOVER enabled.
CREATE VIEW err_mvr_provider_not_role AS
SELECT DISTINCT mp.mvr_owner, mp.mvr, mp.iper, mp.mname1 AS m, mp.pname1 AS p
FROM mvr_period AS mp
JOIN package AS pkg
  ON pkg.owner = mp.mname1 AND pkg.name = mp.pname1
WHERE NOT EXISTS (
    SELECT 1 FROM plays_role AS pr
    WHERE pr.owner = mp.mname1 AND pr.p = mp.pname1 AND pr.role = 'mover_provider'
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_mvr_provider_not_role', 'error', 'reference',
    'MVR {mvr} period {iper}: provider {m}.{p} does not play mover_provider role'
);

-- MVR PERIOD receiver package does not implement the `mover_receiver` role with MOVER enabled.
CREATE VIEW err_mvr_receiver_not_role AS
SELECT DISTINCT mp.mvr_owner, mp.mvr, mp.iper, mp.mname2 AS m, mp.pname2 AS p
FROM mvr_period AS mp
JOIN package AS pkg
  ON pkg.owner = mp.mname2 AND pkg.name = mp.pname2
WHERE NOT EXISTS (
    SELECT 1 FROM plays_role AS pr
    WHERE pr.owner = mp.mname2 AND pr.p = mp.pname2 AND pr.role = 'mover_receiver'
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_mvr_receiver_not_role', 'error', 'reference',
    'MVR {mvr} period {iper}: receiver {m}.{p} does not play mover_receiver role'
);

-- MVR PERIOD provider ID (`id1`) is missing from `role_key` (path role) or out of `1..bound_dim` (bound role).
CREATE VIEW err_mvr_bad_provider_id AS
SELECT DISTINCT
    mp.mvr_owner, mp.mvr, mp.iper,
    mp.mname1 AS m, mp.pname1 AS p, mp.id1
FROM mvr_period AS mp
JOIN package AS pkg
  ON pkg.owner = mp.mname1 AND pkg.name = mp.pname1
JOIN plays_role AS pr
  ON pr.owner = mp.mname1 AND pr.p = mp.pname1 AND pr.role = 'mover_provider'
JOIN role_impl AS ri
  ON ri.role = 'mover_provider' AND ri.component = pkg.package_type
WHERE (
    ri.source_kind = 'path'
    AND NOT EXISTS (
        SELECT 1 FROM role_key AS rk
        WHERE rk.owner = mp.mname1
          AND rk.package = mp.pname1
          AND rk.role = 'mover_provider'
          AND rk.key_id = mp.id1
    )
) OR (
    ri.source_kind = 'bound'
    AND (
        mp.id1 < 1
        OR EXISTS (
            SELECT 1 FROM pkg_dim AS d
            WHERE d.owner = mp.mname1
              AND d.name = mp.pname1
              AND d.dim = ri.bound_dim
              AND mp.id1 > d.value
        )
    )
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_mvr_bad_provider_id', 'error', 'reference',
    'MVR {mvr} period {iper}: provider id {id1} is not a valid mover_provider key of {m}.{p}'
);

-- MVR PERIOD receiver ID (`id2`) is missing from `role_key` (path role) or out of `1..bound_dim` (bound role).
CREATE VIEW err_mvr_bad_receiver_id AS
SELECT DISTINCT
    mp.mvr_owner, mp.mvr, mp.iper,
    mp.mname2 AS m, mp.pname2 AS p, mp.id2
FROM mvr_period AS mp
JOIN package AS pkg
  ON pkg.owner = mp.mname2 AND pkg.name = mp.pname2
JOIN plays_role AS pr
  ON pr.owner = mp.mname2 AND pr.p = mp.pname2 AND pr.role = 'mover_receiver'
JOIN role_impl AS ri
  ON ri.role = 'mover_receiver' AND ri.component = pkg.package_type
WHERE (
    ri.source_kind = 'path'
    AND NOT EXISTS (
        SELECT 1 FROM role_key AS rk
        WHERE rk.owner = mp.mname2
          AND rk.package = mp.pname2
          AND rk.role = 'mover_receiver'
          AND rk.key_id = mp.id2
    )
) OR (
    ri.source_kind = 'bound'
    AND (
        mp.id2 < 1
        OR EXISTS (
            SELECT 1 FROM pkg_dim AS d
            WHERE d.owner = mp.mname2
              AND d.name = mp.pname2
              AND d.dim = ri.bound_dim
              AND mp.id2 > d.value
        )
    )
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_mvr_bad_receiver_id', 'error', 'reference',
    'MVR {mvr} period {iper}: receiver id {id2} is not a valid mover_receiver key of {m}.{p}'
);

-- MVR PERIOD row moves water from a feature to itself (identical model, package, and ID).
CREATE VIEW err_mvr_self_move AS
SELECT DISTINCT
    mvr_owner, mvr, iper,
    mname1 AS m, pname1 AS p, id1 AS id
FROM mvr_period
WHERE mname1 = mname2
  AND pname1 = pname2
  AND id1 = id2;

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_mvr_self_move', 'error', 'structural',
    'MVR {mvr} period {iper}: provider and receiver are the same ({m}.{p} id {id})'
);

-- Exchange-owned MVR omits the required MODELNAMES option.
CREATE VIEW err_mvr_missing_modelnames AS
SELECT DISTINCT e.id AS exg, pkg.name AS mvr
FROM exchange AS e
JOIN package AS pkg
  ON pkg.owner = e.id AND pkg.package_type = 'gwf-mvr'
WHERE NOT EXISTS (
    SELECT 1 FROM pkg_option AS opt
    WHERE opt.owner = e.id
      AND opt.name = pkg.name
      AND opt.option = 'modelnames'
      AND opt.value = 'true'
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_mvr_missing_modelnames', 'error', 'option_coherence',
    'Exchange-owned MVR {mvr} on {exg} must specify the MODELNAMES option'
);

-- Model-owned MVR sets MODELNAMES, which is only allowed on exchange-owned movers.
CREATE VIEW err_mvr_unexpected_modelnames AS
SELECT DISTINCT md.name AS m, pkg.name AS mvr
FROM model AS md
JOIN package AS pkg
  ON pkg.owner = md.name AND pkg.package_type = 'gwf-mvr'
JOIN pkg_option AS opt
  ON opt.owner = md.name
 AND opt.name = pkg.name
 AND opt.option = 'modelnames'
 AND opt.value = 'true';

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_mvr_unexpected_modelnames', 'error', 'option_coherence',
    'Model-owned MVR {mvr} on {m} cannot specify the MODELNAMES option'
);


-- ============================================================================
-- 5. SSM, SPC, and SPCA: flow_model, mutual exclusion, roles, APT suppression
-- ============================================================================

-- SSM SOURCES or FILEINPUT references a package that does not exist in the paired flow model.
CREATE VIEW err_ssm_unknown_flow_package AS
SELECT DISTINCT s.model AS tm, s.ssm, s.pname, fm.fm
FROM ssm_source AS s
JOIN flow_model AS fm ON fm.tm = s.model
WHERE NOT EXISTS (
    SELECT 1 FROM package AS pkg
    WHERE pkg.owner = fm.fm AND pkg.name = s.pname
)
UNION
SELECT DISTINCT f.model AS tm, f.ssm, f.pname, fm.fm
FROM ssm_fileinput AS f
JOIN flow_model AS fm ON fm.tm = f.model
WHERE NOT EXISTS (
    SELECT 1 FROM package AS pkg
    WHERE pkg.owner = fm.fm AND pkg.name = f.pname
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_ssm_unknown_flow_package', 'error', 'reference',
    'SSM {ssm} in model {tm} references unknown flow package {pname} in flow model {fm}'
);

-- SSM SOURCES references an auxiliary variable name not declared on the target flow package.
CREATE VIEW err_ssm_unknown_aux AS
SELECT DISTINCT s.model AS tm, s.ssm, s.pname, s.auxname, fm.fm
FROM ssm_source AS s
JOIN flow_model AS fm ON fm.tm = s.model
JOIN package AS pkg ON pkg.owner = fm.fm AND pkg.name = s.pname
WHERE NOT EXISTS (
    SELECT 1 FROM pkg_aux AS a
    WHERE a.owner = fm.fm AND a.name = s.pname AND a.auxname = s.auxname
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_ssm_unknown_aux', 'error', 'reference',
    'SSM {ssm} in model {tm} references unknown auxiliary {auxname} on {fm}.{pname}'
);

-- SSM lists the same flow package in both SOURCES and FILEINPUT.
CREATE VIEW err_ssm_duplicate_source_fileinput AS
SELECT DISTINCT s.model AS tm, s.ssm, s.pname
FROM ssm_source AS s
JOIN ssm_fileinput AS f
  ON f.model = s.model AND f.ssm = s.ssm AND f.pname = s.pname;

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_ssm_duplicate_source_fileinput', 'error', 'uniqueness',
    'SSM {ssm} in model {tm} lists flow package {pname} in both SOURCES and FILEINPUT'
);

-- List-based SPC targets a layer-array flow package (RCHA/EVTA) when not suppressed by an APT package.
CREATE VIEW err_spc_on_layer_array AS
SELECT DISTINCT sp.owner_model AS tm, sp.id AS spc_id, sp.flow_package AS fp, fm.fm
FROM spc AS sp
JOIN flow_model AS fm ON fm.tm = sp.owner_model
JOIN plays_role AS pr
  ON pr.owner = fm.fm AND pr.p = sp.flow_package AND pr.role = 'layer_array_bound'
WHERE sp.spc_type = 'utl-spc'
  AND NOT EXISTS (
      SELECT 1 FROM apt_paired AS ap
      WHERE ap.tm = sp.owner_model AND ap.fp = sp.flow_package
  );

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_spc_on_layer_array', 'error', 'reference',
    'List SPC {spc_id} in model {tm} cannot target layer-array package {fm}.{fp}; use SPCA'
);

-- Array-based SPCA targets a flow package that is not a layer-array package (RCHA/EVTA).
CREATE VIEW err_spca_not_layer_array AS
SELECT DISTINCT sp.owner_model AS tm, sp.id AS spc_id, sp.flow_package AS fp, fm.fm
FROM spc AS sp
JOIN flow_model AS fm ON fm.tm = sp.owner_model
JOIN package AS pkg ON pkg.owner = fm.fm AND pkg.name = sp.flow_package
WHERE sp.spc_type = 'utl-spca'
  AND NOT EXISTS (
      SELECT 1 FROM apt_paired AS ap
      WHERE ap.tm = sp.owner_model AND ap.fp = sp.flow_package
  )
  AND NOT EXISTS (
      SELECT 1 FROM plays_role AS pr
      WHERE pr.owner = fm.fm AND pr.p = sp.flow_package AND pr.role = 'layer_array_bound'
  );

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_spca_not_layer_array', 'error', 'reference',
    'Array SPCA {spc_id} in model {tm} can only target layer-array packages (RCHA/EVTA), not {fm}.{fp}'
);

-- List-based SPC entry `bndno` is not a valid `bound` key of the target flow package (unless APT-paired).
CREATE VIEW err_spc_bad_bound AS
SELECT DISTINCT
    sp.owner_model AS tm,
    sp.id AS spc_id,
    se.iper,
    se.bndno,
    fm.fm,
    sp.flow_package AS fp
FROM spc AS sp
JOIN flow_model AS fm ON fm.tm = sp.owner_model
JOIN package AS pkg ON pkg.owner = fm.fm AND pkg.name = sp.flow_package
JOIN plays_role AS pr
  ON pr.owner = fm.fm AND pr.p = sp.flow_package AND pr.role = 'bound'
JOIN role_impl AS ri
  ON ri.role = 'bound' AND ri.component = pkg.package_type
JOIN spc_entry AS se ON se.spc = sp.id
WHERE sp.spc_type = 'utl-spc'
  AND NOT EXISTS (
      SELECT 1 FROM apt_paired AS ap
      WHERE ap.tm = sp.owner_model AND ap.fp = sp.flow_package
  )
  AND (
      (
          ri.source_kind = 'path'
          AND NOT EXISTS (
              SELECT 1 FROM role_key AS rk
              WHERE rk.owner = fm.fm
                AND rk.package = sp.flow_package
                AND rk.role = 'bound'
                AND rk.key_id = se.bndno
          )
      ) OR (
          ri.source_kind = 'bound'
          AND (
              se.bndno < 1
              OR EXISTS (
                  SELECT 1 FROM pkg_dim AS d
                  WHERE d.owner = fm.fm
                    AND d.name = sp.flow_package
                    AND d.dim = ri.bound_dim
                    AND se.bndno > d.value
              )
          )
      )
  );

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_spc_bad_bound', 'error', 'reference',
    'SPC {spc_id} period {iper}: bndno {bndno} is not a valid bound key of {fm}.{fp}'
);

-- List-based SPC declares `maxbound` smaller than the paired flow package's `maxbound` (unless APT-paired).
CREATE VIEW err_spc_maxbound_too_small AS
SELECT DISTINCT
    sp.owner_model AS tm,
    sp.id AS spc_id,
    sp.flow_package AS fp,
    fm.fm,
    sp.maxbound AS spc_mb,
    d.value AS fp_mb
FROM spc AS sp
JOIN flow_model AS fm ON fm.tm = sp.owner_model
JOIN pkg_dim AS d
  ON d.owner = fm.fm AND d.name = sp.flow_package AND d.dim = 'maxbound'
WHERE sp.spc_type = 'utl-spc'
  AND sp.maxbound < d.value
  AND NOT EXISTS (
      SELECT 1 FROM apt_paired AS ap
      WHERE ap.tm = sp.owner_model AND ap.fp = sp.flow_package
  );

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_spc_maxbound_too_small', 'error', 'shape',
    'SPC {spc_id} in model {tm} has maxbound {spc_mb} smaller than flow package {fm}.{fp} maxbound {fp_mb}'
);


-- ============================================================================
-- 6. Observations (utl-obs): obs_form dispatch and BOUNDNAMES
-- ============================================================================

-- Observation entry targets a component type that defines no supported observation types.
CREATE VIEW err_obs_unobservable_target AS
SELECT DISTINCT o.target_owner AS owner, o.target, o.target_type
FROM obs_entry AS o
WHERE NOT EXISTS (
    SELECT 1 FROM obs_component AS oc WHERE oc.comp_type = o.target_type
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_obs_unobservable_target', 'error', 'reference',
    'OBS target {owner}.{target} ({target_type}) does not support observations'
);

-- Observation entry requests an observation type not defined on the target component.
CREATE VIEW err_obs_unknown_type AS
SELECT DISTINCT o.target_owner AS owner, o.target, o.target_type, o.obstype
FROM obs_entry AS o
JOIN obs_component AS oc ON oc.comp_type = o.target_type
WHERE NOT EXISTS (
    SELECT 1 FROM obs_type_exists AS obs_t
    WHERE obs_t.comp_type = o.target_type AND obs_t.obstype = o.obstype
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_obs_unknown_type', 'error', 'domain',
    'OBS on {owner}.{target} ({target_type}): unknown observation type {obstype}'
);

-- Observation entry uses an `(id_kind, id2_kind)` slot combination not accepted for that observation type.
CREATE VIEW err_obs_invalid_form AS
SELECT DISTINCT
    o.target_owner AS owner, o.target, o.target_type,
    o.obstype, o.id_kind, o.id2_kind
FROM obs_entry AS o
JOIN obs_type_exists AS obs_t
  ON obs_t.comp_type = o.target_type AND obs_t.obstype = o.obstype
WHERE NOT EXISTS (
    SELECT 1 FROM obs_form AS f
    WHERE f.component = o.target_type
      AND f.obstype = o.obstype
      AND f.id_kind = o.id_kind
      AND f.id2_kind = o.id2_kind
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_obs_invalid_form', 'error', 'conditional',
    'OBS on {owner}.{target} ({target_type}) type {obstype}: invalid id form ({id_kind}, {id2_kind})'
);

-- Observation entry uses a boundname form on a target package that does not enable BOUNDNAMES.
CREATE VIEW err_obs_boundname_without_option AS
SELECT DISTINCT o.target_owner AS owner, o.target, o.target_type, o.obstype
FROM obs_entry AS o
JOIN obs_form AS f
  ON f.component = o.target_type
 AND f.obstype = o.obstype
 AND f.id_kind = o.id_kind
 AND f.id2_kind = o.id2_kind
 AND f.needs_boundnames = 1
WHERE NOT EXISTS (
    SELECT 1 FROM pkg_option AS opt
    WHERE opt.owner = o.target_owner
      AND opt.name = o.target
      AND opt.option = 'boundnames'
      AND opt.value = 'true'
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_obs_boundname_without_option', 'error', 'conditional',
    'OBS on {owner}.{target} ({target_type}) type {obstype} uses a boundname without BOUNDNAMES enabled'
);

-- Observation entry references a boundname (in `id` or `id2`) not defined on the target package.
CREATE VIEW err_obs_unknown_boundname AS
SELECT DISTINCT o.target_owner AS owner, o.target, o.obstype, o.id_text AS bname
FROM obs_entry AS o
JOIN obs_form AS f
  ON f.component = o.target_type
 AND f.obstype = o.obstype
 AND f.id_kind = 'boundname'
 AND f.id2_kind = o.id2_kind
 AND f.needs_boundnames = 1
JOIN pkg_option AS opt
  ON opt.owner = o.target_owner
 AND opt.name = o.target
 AND opt.option = 'boundnames'
 AND opt.value = 'true'
WHERE o.id_kind = 'boundname'
  AND NOT EXISTS (
      SELECT 1 FROM pkg_boundname AS b
      WHERE b.owner = o.target_owner
        AND b.name = o.target
        AND b.boundname = o.id_text
  )
UNION
SELECT DISTINCT o.target_owner AS owner, o.target, o.obstype, o.id2_text AS bname
FROM obs_entry AS o
JOIN obs_form AS f
  ON f.component = o.target_type
 AND f.obstype = o.obstype
 AND f.id_kind = o.id_kind
 AND f.id2_kind = 'boundname'
 AND f.needs_boundnames = 1
JOIN pkg_option AS opt
  ON opt.owner = o.target_owner
 AND opt.name = o.target
 AND opt.option = 'boundnames'
 AND opt.value = 'true'
WHERE o.id2_kind = 'boundname'
  AND NOT EXISTS (
      SELECT 1 FROM pkg_boundname AS b
      WHERE b.owner = o.target_owner
        AND b.name = o.target
        AND b.boundname = o.id2_text
  );

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_obs_unknown_boundname', 'error', 'reference',
    'OBS on {owner}.{target} type {obstype} references unknown boundname {bname}'
);


-- ============================================================================
-- 7. Option coherence
-- ============================================================================

-- NPF enables PERCHED in a model with NEWTON active (unless NPF sets DEV_NO_NEWTON).
CREATE VIEW err_npf_newton_perched AS
SELECT DISTINCT pkg.owner AS m, pkg.name AS p
FROM package AS pkg
JOIN pkg_option AS perched
  ON perched.owner = pkg.owner
 AND perched.name = pkg.name
 AND perched.option = 'perched'
 AND perched.value = 'true'
JOIN pkg_option AS newton
  ON newton.owner = pkg.owner
 AND newton.name = pkg.owner
 AND newton.option = 'newton'
 AND newton.value = 'true'
WHERE pkg.package_type = 'gwf-npf'
  AND NOT EXISTS (
      SELECT 1 FROM pkg_option AS no_newton
      WHERE no_newton.owner = pkg.owner
        AND no_newton.name = pkg.name
        AND no_newton.option = 'dev_no_newton'
        AND no_newton.value = 'true'
  );

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_npf_newton_perched', 'error', 'option_coherence',
    'NPF package {p} in model {m}: PERCHED cannot be used with NEWTON'
);

-- NPF sets ALTERNATIVE_CELL_AVERAGING together with XT3D.
CREATE VIEW err_npf_alt_avg_xt3d AS
SELECT DISTINCT pkg.owner AS m, pkg.name AS p
FROM package AS pkg
JOIN pkg_option AS alt
  ON alt.owner = pkg.owner
 AND alt.name = pkg.name
 AND alt.option = 'alternative_cell_averaging'
JOIN pkg_option AS xt3d
  ON xt3d.owner = pkg.owner
 AND xt3d.name = pkg.name
 AND xt3d.option = 'xt3d'
 AND xt3d.value = 'true'
WHERE pkg.package_type = 'gwf-npf';

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_npf_alt_avg_xt3d', 'error', 'option_coherence',
    'NPF package {p} in model {m}: ALTERNATIVE_CELL_AVERAGING cannot be used with XT3D'
);

-- SFR enables ATS_COURANT without enabling STORAGE.
CREATE VIEW err_sfr_ats_courant_no_storage AS
SELECT DISTINCT pkg.owner AS m, pkg.name AS p
FROM package AS pkg
JOIN pkg_option AS ats
  ON ats.owner = pkg.owner
 AND ats.name = pkg.name
 AND ats.option = 'ats_courant'
 AND ats.value = 'true'
WHERE pkg.package_type = 'gwf-sfr'
  AND NOT EXISTS (
      SELECT 1 FROM pkg_option AS st
      WHERE st.owner = pkg.owner
        AND st.name = pkg.name
        AND st.option = 'storage'
        AND st.value = 'true'
  );

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_sfr_ats_courant_no_storage', 'error', 'option_coherence',
    'SFR package {p} in model {m}: ATS_COURANT requires STORAGE'
);

-- SFR sets UNIT_CONVERSION alongside LENGTH_CONVERSION or TIME_CONVERSION.
CREATE VIEW err_sfr_unit_and_length_time_conv AS
SELECT DISTINCT pkg.owner AS m, pkg.name AS p
FROM package AS pkg
JOIN pkg_option AS u
  ON u.owner = pkg.owner
 AND u.name = pkg.name
 AND u.option = 'unit_conversion'
JOIN pkg_option AS lt
  ON lt.owner = pkg.owner
 AND lt.name = pkg.name
 AND lt.option IN ('length_conversion', 'time_conversion')
WHERE pkg.package_type = 'gwf-sfr';

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_sfr_unit_and_length_time_conv', 'error', 'option_coherence',
    'SFR package {p} in model {m}: UNIT_CONVERSION cannot be combined with LENGTH_CONVERSION or TIME_CONVERSION'
);

-- Package sets AUXMULTNAME to a name not declared in its AUXILIARY option.
CREATE VIEW err_auxmultname_missing_aux AS
SELECT DISTINCT opt.owner AS m, opt.name AS p, opt.value AS auxname
FROM pkg_option AS opt
WHERE opt.option = 'auxmultname'
  AND NOT EXISTS (
      SELECT 1 FROM pkg_aux AS a
      WHERE a.owner = opt.owner AND a.name = opt.name AND a.auxname = opt.value
  );

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_auxmultname_missing_aux', 'error', 'reference',
    'Package {p} in model {m}: AUXMULTNAME {auxname} is not declared in AUXILIARY'
);


-- ============================================================================
-- 8. Package co-occurrence and cross-component consistency
-- ============================================================================

-- Model lacks any discretization package allowed for its model type.
CREATE VIEW err_model_missing_dis AS
SELECT DISTINCT md.name AS m, md.model_type AS mtype
FROM model AS md
JOIN model_type_spec AS spec ON spec.model_type = md.model_type
WHERE NOT EXISTS (
    SELECT 1 FROM model_has_dis AS d WHERE d.m = md.name
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_model_missing_dis', 'error', 'co_occurrence',
    'Model {m} ({mtype}) is missing a required discretization package'
);

-- Transport model lacks MVT/MVE even though its paired flow model has an active Mover (gwf-mvr).
CREATE VIEW err_mvr_requires_mvt AS
SELECT DISTINCT fm.tm, fm.fm
FROM flow_model AS fm
JOIN model_has_mover AS hm ON hm.fm = fm.fm
WHERE NOT EXISTS (
    SELECT 1 FROM model_has_mvt AS mvt WHERE mvt.tm = fm.tm
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_mvr_requires_mvt', 'error', 'co_occurrence',
    'Transport model {tm} requires an MVT/MVE package because flow model {fm} has MVR active'
);

-- Advanced transport package (LKT/SFT/MWT/UZT, LKE/SFE/MWE/UZE) lacks its matching flow package in the flow model.
CREATE VIEW err_apt_missing_flow_pkg AS
SELECT DISTINCT
    fm.tm,
    apt.p,
    apt.ptype,
    apt.fp,
    ac.flow_type,
    fm.fm
FROM flow_model AS fm
JOIN apt_target_flow_pkg AS apt ON apt.tm = fm.tm
JOIN apt_component AS ac ON ac.package_type = apt.ptype
WHERE NOT EXISTS (
    SELECT 1 FROM package AS pkg
    WHERE pkg.owner = fm.fm
      AND pkg.name = apt.fp
      AND pkg.package_type = ac.flow_type
);

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_apt_missing_flow_pkg', 'error', 'co_occurrence',
    'Advanced transport package {p} ({ptype}) in model {tm} requires {flow_type} package {fp} in flow model {fm}'
);

-- Flow model enables XT3D in NPF while also including a Ghost Node Correction (gwf-gnc) package.
CREATE VIEW err_xt3d_with_gnc AS
SELECT DISTINCT npf.owner AS m
FROM package AS npf
JOIN pkg_option AS xt3d
  ON xt3d.owner = npf.owner
 AND xt3d.name = npf.name
 AND xt3d.option = 'xt3d'
 AND xt3d.value = 'true'
JOIN package AS gnc
  ON gnc.owner = npf.owner
 AND gnc.package_type = 'gwf-gnc'
WHERE npf.package_type = 'gwf-npf';

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_xt3d_with_gnc', 'error', 'co_occurrence',
    'Model {m} cannot use XT3D in NPF together with a GNC package'
);

-- Lake package enables IMPLICIT in a flow model that also includes Buoyancy (gwf-buy).
CREATE VIEW err_lak_implicit_with_buy AS
SELECT DISTINCT lak.owner AS m, lak.name AS p
FROM package AS lak
JOIN pkg_option AS imp
  ON imp.owner = lak.owner
 AND imp.name = lak.name
 AND imp.option = 'implicit'
 AND imp.value = 'true'
JOIN package AS buy
  ON buy.owner = lak.owner
 AND buy.package_type = 'gwf-buy'
WHERE lak.package_type = 'gwf-lak';

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_lak_implicit_with_buy', 'error', 'co_occurrence',
    'LAK package {p} in model {m}: IMPLICIT cannot be used with BUY'
);

-- Overland flow (olf-nam) model lacks its required Diffusive Wave (olf-dfw) package.
CREATE VIEW err_olf_missing_dfw AS
SELECT DISTINCT md.name AS m
FROM model AS md
WHERE md.model_type = 'olf-nam'
  AND NOT EXISTS (
      SELECT 1 FROM package AS pkg
      WHERE pkg.owner = md.name AND pkg.package_type = 'olf-dfw'
  );

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_olf_missing_dfw', 'error', 'co_occurrence',
    'OLF model {m} requires a DFW package'
);

-- Layer-array stress package (RCHA/EVTA) is attached to a DISU model, which is not supported.
CREATE VIEW err_array_input_disu AS
SELECT DISTINCT md.name AS m, pkg.name AS p, pkg.package_type AS ptype
FROM model AS md
JOIN package AS pkg
  ON pkg.owner = md.name
 AND pkg.package_type IN ('gwf-rcha', 'gwf-evta')
WHERE md.grid_type = 'gwf-disu';

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_array_input_disu', 'error', 'layout',
    'Layer-array package {p} ({ptype}) in model {m} is not supported on DISU grids'
);

-- Tightly coupled same-process exchange connects two models assigned to different solutions.
CREATE VIEW err_exchange_different_solutions AS
SELECT DISTINCT e.id AS exg, e.model1 AS m1, e.model2 AS m2
FROM exchange AS e
JOIN model_in_solution AS s1 ON s1.m = e.model1
JOIN model_in_solution AS s2 ON s2.m = e.model2
WHERE e.exchange_type IN ('exg-gwfgwf', 'exg-gwtgwt', 'exg-gwegwe')
  AND NOT EXISTS (
      SELECT 1 FROM same_solution AS ss
      WHERE ss.m1 = e.model1 AND ss.m2 = e.model2
  );

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_exchange_different_solutions', 'error', 'consistency',
    'Exchange {exg}: coupled models {m1} and {m2} are not assigned to the same solution'
);

-- Flow-transport exchange pairs a flow model and transport model whose grid dimensions differ.
CREATE VIEW err_flow_transport_grid_mismatch AS
SELECT DISTINCT e.id AS exg, e.model1 AS fm, e.model2 AS tm
FROM exchange AS e
JOIN model_grid_dim AS g1 ON g1.model = e.model1
JOIN model_grid_dim AS g2 ON g2.model = e.model2
WHERE e.exchange_type IN ('exg-gwfgwt', 'exg-gwfgwe')
  AND NOT EXISTS (
      SELECT 1 FROM grids_match AS gm
      WHERE gm.m1 = e.model1 AND gm.m2 = e.model2
  );

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_flow_transport_grid_mismatch', 'error', 'consistency',
    'Exchange {exg}: flow model {fm} and transport model {tm} have mismatched grid dimensions'
);


-- ============================================================================
-- 9. Structural and recursive graph constraints
-- ============================================================================

-- SFR reach connection `a -> b` lacks the matching reverse connection (`b -> a` in the opposite direction).
CREATE VIEW err_sfr_conn_not_reciprocal AS
SELECT DISTINCT c.model AS m, c.pkg AS p, c.ifno AS a, c.target AS b
FROM sfr_conn AS c
WHERE c.direction = 'downstream'
  AND NOT EXISTS (
      SELECT 1 FROM sfr_conn AS rev
      WHERE rev.model = c.model
        AND rev.pkg = c.pkg
        AND rev.ifno = c.target
        AND rev.target = c.ifno
        AND rev.direction = 'upstream'
  )
UNION
SELECT DISTINCT c.model AS m, c.pkg AS p, c.ifno AS a, c.target AS b
FROM sfr_conn AS c
WHERE c.direction = 'upstream'
  AND NOT EXISTS (
      SELECT 1 FROM sfr_conn AS rev
      WHERE rev.model = c.model
        AND rev.pkg = c.pkg
        AND rev.ifno = c.target
        AND rev.target = c.ifno
        AND rev.direction = 'downstream'
  );

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'err_sfr_conn_not_reciprocal', 'error', 'structural',
    'SFR package {p} in model {m}: reach connection {a} -> {b} is not reciprocal'
);

-- SFR reach can reach itself along downstream connections, forming a directed cycle.
CREATE VIEW warn_sfr_cycle AS
SELECT DISTINCT m, p, a AS r
FROM sfr_reaches
WHERE a = b;

INSERT INTO rule_meta (name, severity, kind, message) VALUES (
    'warn_sfr_cycle', 'warning', 'structural',
    'SFR package {p} in model {m}: reach {r} participates in a directed cycle'
);
