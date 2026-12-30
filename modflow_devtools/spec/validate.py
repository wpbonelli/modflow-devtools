"""Static validator for the unified MODFLOW 6 specification."""

from __future__ import annotations

from modflow_devtools.spec._common import ValidationIssue, raise_on_issues
from modflow_devtools.spec.memory import MemoryArray
from modflow_devtools.spec.schema import (
    Array,
    ComponentBase,
    InputField,
    List,
    Option,
    Record,
    Spec,
    Union,
    iter_subfields,
)


def _resolve_local_path(component: ComponentBase, path: str) -> InputField | None:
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


def _locate_option_name(comp: ComponentBase, field_name: str) -> str | None:
    opt_block = (comp.blocks or {}).get("options")
    if opt_block is None:
        return None
    for top_name, field in opt_block.fields.items():
        if any(f.name == field_name for f in iter_subfields(field)):
            return top_name
    return None


def _as_list(value: str | list[str] | None) -> list[str]:
    if value is None:
        return []
    return [value] if isinstance(value, str) else list(value)


def _valid_logical_sources(cname: str, spec: Spec) -> set[str]:
    comp = spec.components[cname]
    valid = set(comp.get_fields(recurse=True).keys())

    # Fields from sibling variants sharing the same base component (e.g., cellid on RCH for RCHA).
    for sibling in spec.variant_family(cname):
        scomp = spec.components.get(sibling)
        if scomp is not None:
            valid.update(scomp.get_fields(recurse=True).keys())

    # Dependent variable of this model or its owning model (e.g., head, concentration).
    models = spec.models
    if cname in models and models[cname].dependent_variable is not None:
        valid.add(models[cname].dependent_variable)  # type: ignore[arg-type]
    parents = [comp.parent] if isinstance(comp.parent, str) else list(comp.parent or [])
    for parent in parents:
        if parent in models and models[parent].dependent_variable is not None:
            valid.add(models[parent].dependent_variable)  # type: ignore[arg-type]
    return valid


def _validate_options(spec: Spec) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for cname, comp in sorted(spec.components.items()):
        opt_block = (comp.blocks or {}).get("options")
        if opt_block is None:
            continue
        base_name = spec.base_component(cname)
        for opt_name, field in opt_block.fields.items():
            if spec.option(cname, opt_name) is None:
                issues.append(
                    ValidationIssue(
                        check="option_coverage",
                        subject=f"{cname}.options.{opt_name}",
                        message=(
                            f"Option {opt_name!r} has no label on {cname!r} and is not in "
                            "common.toml"
                        ),
                    )
                )
            elif field.label is not None:
                local_opt = Option(
                    label=field.label,
                    affects_values=field.affects_values,
                    notes=field.notes,
                )
                common_opt = spec.common.options.get(opt_name)
                if common_opt is not None and common_opt == local_opt:
                    issues.append(
                        ValidationIssue(
                            check="option_redundant",
                            subject=f"{cname}.options.{opt_name}",
                            message=(
                                f"Option {opt_name!r} on {cname!r} duplicates common.toml; "
                                "omit label unless overriding"
                            ),
                        )
                    )
                elif base_name is not None:
                    base_opt = spec.option(base_name, opt_name)
                    if base_opt is not None and base_opt == local_opt:
                        issues.append(
                            ValidationIssue(
                                check="option_redundant",
                                subject=f"{cname}.options.{opt_name}",
                                message=(
                                    f"Option {opt_name!r} on variant {cname!r} duplicates "
                                    f"base {base_name!r}; omit label unless overriding"
                                ),
                            )
                        )
    return issues


def _validate_models(spec: Spec) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for mname, mspec in sorted(spec.models.items()):
        if mspec.solution is not None and mspec.solution not in spec.components:
            issues.append(
                ValidationIssue(
                    check="model_metadata",
                    subject=mname,
                    message=f"Solution {mspec.solution!r} does not exist in spec",
                )
            )
        for dis_name in mspec.discretizations:
            if dis_name not in spec.components:
                issues.append(
                    ValidationIssue(
                        check="model_metadata",
                        subject=f"{mname}.{dis_name}",
                        message=f"Discretization {dis_name!r} does not exist in spec",
                    )
                )
    return issues


def _validate_variants(spec: Spec) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    variants = spec.variants
    for vname, vspec in sorted(variants.items()):
        comp = spec.components[vname]
        if vspec.base == vname:
            issues.append(
                ValidationIssue(
                    check="variant_base",
                    subject=vname,
                    message=f"Variant {vname!r} cannot reference itself as base",
                )
            )
        elif vspec.base not in spec.components:
            issues.append(
                ValidationIssue(
                    check="variant_base",
                    subject=vname,
                    message=f"Variant base component {vspec.base!r} does not exist in spec",
                )
            )
        elif vspec.base in variants:
            issues.append(
                ValidationIssue(
                    check="variant_base",
                    subject=vname,
                    message=f"Variant base {vspec.base!r} cannot itself be a variant",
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
        opt = spec.option(vname, vspec.option)
        if opt is None:
            issues.append(
                ValidationIssue(
                    check="variant_option",
                    subject=f"{vname}.{vspec.option}",
                    message=f"Variant option {vspec.option!r} is not classified",
                )
            )
        elif opt.label not in ("layout", "mixed"):
            issues.append(
                ValidationIssue(
                    check="variant_option",
                    subject=f"{vname}.{vspec.option}",
                    message=(
                        f"Variant option {vspec.option!r} has label {opt.label!r}, "
                        "expected 'layout' or 'mixed'"
                    ),
                )
            )
    return issues


def _validate_roles(spec: Spec) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for rname, rspec in sorted(spec.common.roles.items()):
        if rspec.gate_option is not None and not spec.implementations_of(rname):
            if rspec.gate_option not in spec.common.options:
                issues.append(
                    ValidationIssue(
                        check="role_gate",
                        subject=rname,
                        message=(
                            f"Role {rname!r}: gate_option {rspec.gate_option!r} is not in "
                            "common.toml options"
                        ),
                    )
                )

    for cname, comp in sorted(spec.components.items()):
        if not comp.roles:
            continue
        opt_block = (comp.blocks or {}).get("options")
        opt_names = set(opt_block.fields) if opt_block is not None else set()
        for rname, impl in sorted(comp.roles.items()):
            role = spec.common.roles.get(rname)
            if role is None:
                issues.append(
                    ValidationIssue(
                        check="role_unknown",
                        subject=f"{rname}.{cname}",
                        message=f"Role {rname!r} is not defined in common.toml",
                    )
                )
                continue
            gate = impl.when or role.gate_option
            if gate is not None:
                if gate not in opt_names:
                    issues.append(
                        ValidationIssue(
                            check="role_gate",
                            subject=f"{rname}.{cname}",
                            message=f"Gate option {gate!r} is not in {cname}'s options block",
                        )
                    )
                if spec.option(cname, gate) is None:
                    issues.append(
                        ValidationIssue(
                            check="role_gate",
                            subject=f"{rname}.{cname}",
                            message=f"Gate option {gate!r} is not classified on {cname!r}",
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
                if impl.bound not in spec.input_dims(cname):
                    issues.append(
                        ValidationIssue(
                            check="role_bound",
                            subject=f"{rname}.{cname}",
                            message=f"Bound dimension {impl.bound!r} is not visible in {cname}",
                        )
                    )
            elif impl.kind == "ncpl":
                if "ncpl" not in spec.input_dims(cname):
                    issues.append(
                        ValidationIssue(
                            check="role_ncpl",
                            subject=f"{rname}.{cname}",
                            message=f"Component {cname!r} does not see 'ncpl' dimension",
                        )
                    )
    return issues


def _validate_memory(spec: Spec) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for cname, comp in sorted(spec.components.items()):
        if not comp.memory:
            continue

        visible_dims = spec.all_dims_for(cname)
        all_file_fields = set(comp.get_fields(recurse=True).keys())
        opt_block = (comp.blocks or {}).get("options")
        comp_opt_names = set(opt_block.fields) if opt_block is not None else set()
        valid_logical = _valid_logical_sources(cname, spec)

        for vname, var in sorted(comp.memory.items()):
            subject = f"{cname}.{vname}"

            # 1. Array shape dimensions must resolve in InputDim | RuntimeDim.
            if isinstance(var, MemoryArray):
                for dim in var.shape:
                    if dim not in visible_dims:
                        issues.append(
                            ValidationIssue(
                                check="memory_shape",
                                subject=subject,
                                message=(
                                    f"Shape dimension {dim!r} is not a visible InputDim or "
                                    f"RuntimeDim on {cname!r}"
                                ),
                            )
                        )

            # 2. file_source entries must resolve in the component's input-file fields.
            for fref in _as_list(var.file_source):
                if fref not in all_file_fields:
                    issues.append(
                        ValidationIssue(
                            check="memory_file_source",
                            subject=subject,
                            message=(
                                f"file_source {fref!r} does not name an input field on {cname!r}"
                            ),
                        )
                    )

            # 3. logical_source entries must resolve against component / variant / model state.
            for lref in _as_list(var.logical_source):
                if lref not in valid_logical:
                    issues.append(
                        ValidationIssue(
                            check="memory_logical_source",
                            subject=subject,
                            message=(
                                f"logical_source {lref!r} does not resolve on {cname!r}, "
                                "its variant family, or its model's dependent variable"
                            ),
                        )
                    )

            # 4. encoding_flags must name layout/mixed options on the component.
            for flag in var.encoding_flags or []:
                opt = spec.option(cname, flag)
                if opt is None:
                    issues.append(
                        ValidationIssue(
                            check="memory_encoding_flag",
                            subject=subject,
                            message=f"encoding_flags entry {flag!r} is not classified",
                        )
                    )
                elif opt.label not in ("layout", "mixed"):
                    issues.append(
                        ValidationIssue(
                            check="memory_encoding_flag",
                            subject=subject,
                            message=(
                                f"encoding_flags entry {flag!r} has label {opt.label!r}; "
                                "expected 'layout' or 'mixed'"
                            ),
                        )
                    )
                if flag not in comp_opt_names:
                    issues.append(
                        ValidationIssue(
                            check="memory_encoding_flag",
                            subject=subject,
                            message=(
                                f"encoding_flags entry {flag!r} is not an option on "
                                f"component {cname!r}"
                            ),
                        )
                    )

            # 5. Variables backed solely by directive or layout options must not be settable.
            if var.settable and isinstance(var.file_source, str):
                top_opt = _locate_option_name(comp, var.file_source)
                if top_opt is not None:
                    opt = spec.option(cname, top_opt)
                    if opt is not None and opt.label in ("directive", "layout"):
                        issues.append(
                            ValidationIssue(
                                check="memory_directive_not_settable",
                                subject=subject,
                                message=(
                                    f"Variable backed by {opt.label!r} option {top_opt!r} "
                                    "must not be marked settable=True"
                                ),
                            )
                        )
    return issues


def validate(spec: Spec) -> list[ValidationIssue]:
    """Check cross-scope consistency across options, models, variants, roles, and memory."""
    issues: list[ValidationIssue] = []
    issues.extend(_validate_options(spec))
    issues.extend(_validate_models(spec))
    issues.extend(_validate_variants(spec))
    issues.extend(_validate_roles(spec))
    issues.extend(_validate_memory(spec))
    return issues


def check_strict(spec: Spec) -> None:
    """Raise ``ValueError`` if ``validate(spec)`` reports any issues."""
    raise_on_issues("Specification validation", validate(spec))
