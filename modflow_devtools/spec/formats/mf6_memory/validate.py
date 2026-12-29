"""Static cross-layer validator for Layer 3b (``formats/mf6_memory/``)."""

from __future__ import annotations

from typing import Any

from modflow_devtools.spec.formats.mf6_files.schema import Component, Mf6FileSpecs
from modflow_devtools.spec.formats.mf6_memory.schema import MemoryArray, Mf6MemorySpecs
from modflow_devtools.spec.logical.schema import LogicalSpec
from modflow_devtools.spec.logical.validate import ValidationIssue


def _contains_field(node: Any, target: str) -> bool:
    if getattr(node, "name", None) == target:
        return True
    ntype = getattr(node, "type", None)
    if ntype == "record":
        return any(_contains_field(ch, target) for ch in node.fields.values())
    if ntype == "union":
        return any(_contains_field(ch, target) for ch in node.arms.values())
    if ntype == "list":
        return _contains_field(node.item, target)
    return False


def _locate_option_name(comp: Component, field_name: str) -> str | None:
    """Return the enclosing top-level option name if ``field_name`` lives in ``options``."""
    opt_block = (comp.blocks or {}).get("options")
    if opt_block is None:
        return None
    for top_name, field in opt_block.fields.items():
        if _contains_field(field, field_name):
            return top_name
    return None


def _valid_logical_sources(
    cname: str,
    file_specs: Mf6FileSpecs,
    logical: LogicalSpec,
) -> set[str]:
    """Return valid ``logical_source`` names for ``cname`` across Layer 1 and Layer 3a."""
    comp = file_specs.components[cname]
    valid = set(comp.get_fields(recurse=True).keys())

    # Fields from sibling variants of the same Layer 1 concept (e.g., cellid on RCH for RCHA).
    concept = logical.concept_for(cname)
    if concept is not None:
        for variant in concept.variants:
            vcomp = file_specs.components.get(variant.component)
            if vcomp is not None:
                valid.update(vcomp.get_fields(recurse=True).keys())

    # Dependent variable of this model or its owning model (e.g., head, concentration).
    if cname in logical.simulation.models:
        dep = logical.simulation.models[cname].dependent_variable
        if dep is not None:
            valid.add(dep)
    parents = [comp.parent] if isinstance(comp.parent, str) else list(comp.parent or [])
    for parent in parents:
        if parent in logical.simulation.models:
            dep = logical.simulation.models[parent].dependent_variable
            if dep is not None:
                valid.add(dep)
    return valid


def _as_list(value: str | list[str] | None) -> list[str]:
    if value is None:
        return []
    return [value] if isinstance(value, str) else list(value)


def validate_memory(
    memory_specs: Mf6MemorySpecs,
    file_specs: Mf6FileSpecs,
    logical: LogicalSpec,
) -> list[ValidationIssue]:
    """Validate Layer 3b ``memory_specs`` against Layer 3a ``file_specs`` and Layer 1 ``logical``.

    Enforces Invariant #7 of the layered specification boundary contract:
    every memory component exists in ``file_specs``, every array shape dimension
    resolves in ``InputDim | RuntimeDim``, every ``file_source`` resolves in
    ``file_specs``, every ``logical_source`` resolves against Layer 1/3a, every
    ``encoding_flags`` entry names a ``"layout"`` or ``"mixed"`` option in
    ``logical/options.toml`` that is accepted by the component, and no variable
    backed solely by a ``"directive"`` or ``"layout"`` option is ``settable``.
    """
    issues: list[ValidationIssue] = []

    for cname, mspec in sorted(memory_specs.components.items()):
        file_comp = file_specs.components.get(cname)
        if file_comp is None:
            issues.append(
                ValidationIssue(
                    check="memory_component",
                    subject=cname,
                    message=f"Memory spec component {cname!r} does not exist in Mf6FileSpecs",
                )
            )
            continue

        visible_dims = memory_specs.all_dims_for(cname, file_specs)
        all_file_fields = set(file_comp.get_fields(recurse=True).keys())
        opt_block = (file_comp.blocks or {}).get("options")
        comp_opt_names = set(opt_block.fields) if opt_block is not None else set()
        valid_logical = _valid_logical_sources(cname, file_specs, logical)

        for vname, var in sorted(mspec.variables.items()):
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

            # 2. file_source entries must resolve in the component's Layer 3a fields.
            for fref in _as_list(var.file_source):
                if fref not in all_file_fields:
                    issues.append(
                        ValidationIssue(
                            check="memory_file_source",
                            subject=subject,
                            message=(
                                f"file_source {fref!r} does not name a field in "
                                f"formats/mf6_files/{cname}.toml"
                            ),
                        )
                    )

            # 3. logical_source entries must resolve against Layer 1 / concept / component fields.
            for lref in _as_list(var.logical_source):
                if lref not in valid_logical:
                    issues.append(
                        ValidationIssue(
                            check="memory_logical_source",
                            subject=subject,
                            message=(
                                f"logical_source {lref!r} does not resolve on {cname!r}, "
                                "its concept variants, or its model's dependent variable"
                            ),
                        )
                    )

            # 4. encoding_flags must name layout/mixed options in options.toml AND on component.
            for flag in var.encoding_flags or []:
                opt_spec = logical.options.options.get(flag)
                if opt_spec is None:
                    issues.append(
                        ValidationIssue(
                            check="memory_encoding_flag",
                            subject=subject,
                            message=f"encoding_flags entry {flag!r} is missing from options.toml",
                        )
                    )
                elif opt_spec.label not in ("layout", "mixed"):
                    issues.append(
                        ValidationIssue(
                            check="memory_encoding_flag",
                            subject=subject,
                            message=(
                                f"encoding_flags entry {flag!r} has label {opt_spec.label!r} "
                                "in options.toml; expected 'layout' or 'mixed'"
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
            if var.settable is True and isinstance(var.file_source, str):
                top_opt = _locate_option_name(file_comp, var.file_source)
                if top_opt is not None:
                    opt_spec = logical.options.options.get(top_opt)
                    if opt_spec is not None and opt_spec.label in ("directive", "layout"):
                        issues.append(
                            ValidationIssue(
                                check="memory_directive_not_settable",
                                subject=subject,
                                message=(
                                    f"Variable backed by {opt_spec.label!r} option {top_opt!r} "
                                    "must not be marked settable=True"
                                ),
                            )
                        )

    return issues


def check_memory_strict(
    memory_specs: Mf6MemorySpecs,
    file_specs: Mf6FileSpecs,
    logical: LogicalSpec,
) -> None:
    """Raise ``ValueError`` if ``validate_memory`` reports any issues."""
    issues = validate_memory(memory_specs, file_specs, logical)
    if issues:
        lines = [f"- [{i.check}] {i.subject}: {i.message}" for i in issues]
        raise ValueError(
            f"Memory specification validation failed ({len(issues)} issues):\n" + "\n".join(lines)
        )
