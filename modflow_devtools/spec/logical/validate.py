"""Static validator for the logical specification against file-format IDLs."""

from __future__ import annotations

from modflow_devtools.spec._common import ValidationIssue, raise_on_issues
from modflow_devtools.spec.formats.mf6_files.schema import (
    Array,
    CellID,
    Component,
    File,
    InputField,
    List,
    Mf6FileSpecs,
    Record,
    Union,
    admits,
    iter_files_with_context,
    iter_subfields,
)
from modflow_devtools.spec.logical.schema import LogicalSpec, infer_entity


def _resolve_local_path(component: Component, path: str) -> InputField | None:
    block_name, field_name = path.split(".")
    block = (component.blocks or {}).get(block_name)
    if block is None:
        return None
    if field_name in block.fields:
        return block.fields[field_name]
    for field in block.fields.values():
        if not isinstance(field, List):
            continue
        item = field.item
        if isinstance(item, Record):
            if field_name in item.fields:
                return item.fields[field_name]
        elif isinstance(item, Union):
            for arm in item.arms.values():
                if isinstance(arm, Record) and field_name in arm.fields:
                    return arm.fields[field_name]
    return None


def _validate_options_coverage(
    spec: LogicalSpec, file_specs: Mf6FileSpecs
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for cname in sorted(spec.options.components):
        if cname not in file_specs.components:
            issues.append(
                ValidationIssue(
                    check="option_component",
                    subject=cname,
                    message=f"Component {cname!r} in logical/options.toml does not exist in specs",
                )
            )
    for cname, comp in sorted(file_specs.components.items()):
        opt_block = (comp.blocks or {}).get("options")
        if opt_block is None:
            continue
        for opt_name in opt_block.fields:
            if spec.option(cname, opt_name) is None:
                issues.append(
                    ValidationIssue(
                        check="option_coverage",
                        subject=f"{cname}.options.{opt_name}",
                        message=f"Option {opt_name!r} is missing from logical/options.toml",
                    )
                )
    return issues


def _validate_models(spec: LogicalSpec, file_specs: Mf6FileSpecs) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    file_models = {n for n, c in file_specs.components.items() if c.type == "model"}
    for mname in sorted(file_models - set(spec.simulation.models)):
        issues.append(
            ValidationIssue(
                check="model_metadata",
                subject=mname,
                message=(
                    f"Model component {mname!r} is missing from logical/simulation.toml [models]"
                ),
            )
        )
    for mname, mspec in sorted(spec.simulation.models.items()):
        if mname not in file_specs.components:
            issues.append(
                ValidationIssue(
                    check="model_metadata",
                    subject=mname,
                    message=f"Model {mname!r} in simulation.toml does not exist in specs",
                )
            )
            continue
        if mspec.solution is not None and mspec.solution not in file_specs.components:
            issues.append(
                ValidationIssue(
                    check="model_metadata",
                    subject=mname,
                    message=f"Solution {mspec.solution!r} does not exist in specs",
                )
            )
        for dis_name in mspec.discretizations:
            if dis_name not in file_specs.components:
                issues.append(
                    ValidationIssue(
                        check="model_metadata",
                        subject=f"{mname}.{dis_name}",
                        message=f"Discretization {dis_name!r} does not exist in specs",
                    )
                )
    return issues


def _validate_roles(spec: LogicalSpec, file_specs: Mf6FileSpecs) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for rname, rspec in sorted(spec.roles.roles.items()):
        for cname, impl in sorted(rspec.implementations.items()):
            comp = file_specs.components.get(cname)
            if comp is None:
                issues.append(
                    ValidationIssue(
                        check="role_component",
                        subject=f"{rname}.{cname}",
                        message=f"Component {cname!r} does not exist in specs",
                    )
                )
                continue
            opt_block = (comp.blocks or {}).get("options")
            opt_names = set(opt_block.fields) if opt_block is not None else set()
            gate = impl.when or rspec.gate_option
            if gate is not None and gate not in opt_names:
                issues.append(
                    ValidationIssue(
                        check="role_gate",
                        subject=f"{rname}.{cname}",
                        message=f"Gate option {gate!r} is not in {cname}'s options block",
                    )
                )
            if impl.path is not None:
                target = _resolve_local_path(comp, impl.path)
                if target is None:
                    issues.append(
                        ValidationIssue(
                            check="role_path",
                            subject=f"{rname}.{cname}",
                            message=f"Path {impl.path!r} does not exist in {cname}",
                        )
                    )
                else:
                    has_pk = getattr(target, "pk", None) is not None
                    is_str_array = isinstance(target, Array) and target.dtype == "string"
                    if not (has_pk or is_str_array):
                        issues.append(
                            ValidationIssue(
                                check="role_path",
                                subject=f"{rname}.{cname}",
                                message=(
                                    f"Path {impl.path!r} in {cname} must reference a pk column "
                                    "or string array"
                                ),
                            )
                        )
            elif impl.bound is not None:
                if impl.bound not in file_specs.input_dims(cname):
                    issues.append(
                        ValidationIssue(
                            check="role_bound",
                            subject=f"{rname}.{cname}",
                            message=f"Bound dimension {impl.bound!r} is not visible in {cname}",
                        )
                    )
            elif impl.kind == "ncpl":
                if "ncpl" not in file_specs.input_dims(cname):
                    issues.append(
                        ValidationIssue(
                            check="role_ncpl",
                            subject=f"{rname}.{cname}",
                            message=f"Component {cname!r} does not see 'ncpl' dimension",
                        )
                    )
    return issues


def _validate_variants(spec: LogicalSpec, file_specs: Mf6FileSpecs) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for vname, vspec in sorted(spec.simulation.variants.items()):
        comp = file_specs.components.get(vname)
        if comp is None:
            issues.append(
                ValidationIssue(
                    check="variant_component",
                    subject=vname,
                    message=f"Variant component {vname!r} does not exist in specs",
                )
            )
            continue
        if vspec.base not in file_specs.components:
            issues.append(
                ValidationIssue(
                    check="variant_base",
                    subject=vname,
                    message=f"Variant base component {vspec.base!r} does not exist in specs",
                )
            )
        opt_block = (comp.blocks or {}).get("options")
        opt_names = set(opt_block.fields) if opt_block is not None else set()
        if vspec.option not in opt_names:
            issues.append(
                ValidationIssue(
                    check="variant_option",
                    subject=f"{vname}.{vspec.option}",
                    message=f"Variant option {vspec.option!r} is not in {vname}'s options block",
                )
            )
    return issues


def _target_entities_for_file(
    file_field: File, parent: Component, file_specs: Mf6FileSpecs
) -> set[str]:
    if file_field.component is None:
        return set()
    children = file_specs.children(parent.name)
    matched = [c for c in children.values() if admits(file_field.component, c)]
    return {infer_entity(c) for c in matched}


def _validate_hosts(spec: LogicalSpec, file_specs: Mf6FileSpecs) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for cname, comp in sorted(file_specs.components.items()):
        for bname, block in (comp.blocks or {}).items():
            for file_field, _, _ in iter_files_with_context(block.fields):
                if not file_field.hosts:
                    continue
                target_entities = _target_entities_for_file(file_field, comp, file_specs)
                if not target_entities:
                    issues.append(
                        ValidationIssue(
                            check="hosts_target",
                            subject=f"{cname}.{bname}.{file_field.name}",
                            message="File field declares hosts but matches no child entity",
                        )
                    )
                    continue
                for child_attr in file_field.hosts:
                    for entity_name in sorted(target_entities):
                        entity = spec.simulation.entities.get(entity_name)
                        if entity is None or child_attr not in entity.hosted_fields():
                            issues.append(
                                ValidationIssue(
                                    check="hosts_entity_attr",
                                    subject=f"{cname}.{bname}.{file_field.name}",
                                    message=(
                                        f"hosts attribute {child_attr!r} is not declared on "
                                        f"target entity {entity_name!r} in simulation.toml"
                                    ),
                                )
                            )
    return issues


def _validate_cellid_models(spec: LogicalSpec, file_specs: Mf6FileSpecs) -> list[ValidationIssue]:
    exchange_entity = spec.simulation.entities.get("exchange")
    valid_arrows = set(exchange_entity.arrows) if exchange_entity is not None else set()
    issues: list[ValidationIssue] = []
    for cname, comp in sorted(file_specs.components.items()):
        all_roots: list[tuple[str, InputField]] = [
            (bname, f) for bname, b in (comp.blocks or {}).items() for f in b.fields.values()
        ] + [("observations", f) for f in (comp.observations or {}).values()]
        for scope_name, root in all_roots:
            for field in iter_subfields(root):
                if not (
                    isinstance(field, CellID)
                    or (isinstance(field, Array) and field.dtype == "cellid")
                ):
                    continue
                if field.model is not None and field.model not in valid_arrows:
                    issues.append(
                        ValidationIssue(
                            check="cellid_model",
                            subject=f"{cname}.{scope_name}.{field.name}",
                            message=(
                                f"cellid model {field.model!r} is not an Exchange arrow in "
                                f"simulation.toml ({sorted(valid_arrows)!r})"
                            ),
                        )
                    )
    return issues


def validate_logical(spec: LogicalSpec, file_specs: Mf6FileSpecs) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    issues.extend(_validate_options_coverage(spec, file_specs))
    issues.extend(_validate_models(spec, file_specs))
    issues.extend(_validate_roles(spec, file_specs))
    issues.extend(_validate_variants(spec, file_specs))
    issues.extend(_validate_hosts(spec, file_specs))
    issues.extend(_validate_cellid_models(spec, file_specs))
    return issues


def check_logical_strict(spec: LogicalSpec, file_specs: Mf6FileSpecs) -> None:
    raise_on_issues("Logical specification validation", validate_logical(spec, file_specs))
