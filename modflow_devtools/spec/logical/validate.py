"""Static cross-layer validator for Layer 1 (`logical/`) against file-format IDLs."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from modflow_devtools.spec.formats.mf6_files.schema import Mf6FileSpecs, admits
from modflow_devtools.spec.logical.schema import LogicalSpec, infer_entity

if TYPE_CHECKING:
    from modflow_devtools.spec.logical.schema import AnyComponent, AnyFileSpecs

_IDENT_RE = re.compile(r"^[A-Za-z_]\w*$")


@dataclass(frozen=True)
class ValidationIssue:
    """A single static cross-layer validation failure."""

    check: str
    subject: str
    message: str


def _iter_files_in_records(
    fields: Mapping[str, Any],
    *,
    record_siblings: Mapping[str, Any] | None = None,
    record_name: str = "",
) -> Iterator[tuple[str, Mapping[str, Any], Any]]:
    """Yield ``(record_name, enclosing_record_siblings, file_field)`` for binding records."""
    for field in fields.values():
        ftype = getattr(field, "type", None)
        if ftype == "file" and record_siblings is not None:
            yield record_name, record_siblings, field
        elif ftype == "record":
            merged = {**(record_siblings or {}), **field.fields}
            yield from _iter_files_in_records(
                field.fields, record_siblings=merged, record_name=field.name
            )
        elif ftype == "union":
            yield from _iter_files_in_records(
                field.arms, record_siblings=record_siblings, record_name=record_name
            )
        elif ftype == "list":
            item = field.item
            if getattr(item, "type", None) == "record":
                yield from _iter_files_in_records(
                    item.fields, record_siblings=item.fields, record_name=item.name
                )
            else:
                yield from _iter_files_in_records(
                    item.arms, record_siblings=None, record_name=item.name
                )


def _iter_subfields(field: Any) -> Iterator[Any]:
    yield field
    ftype = getattr(field, "type", None)
    if ftype == "record":
        for child in field.fields.values():
            yield from _iter_subfields(child)
    elif ftype == "union":
        for child in field.arms.values():
            yield from _iter_subfields(child)
    elif ftype == "list":
        yield from _iter_subfields(field.item)


def _resolve_local_path(component: AnyComponent, path: str) -> Any | None:
    """Resolve ``block.field`` to a list column or top-level field inside ``component``."""
    block_name, field_name = path.split(".")
    block = (component.blocks or {}).get(block_name)
    if block is None:
        return None
    if field_name in block.fields:
        return block.fields[field_name]
    for field in block.fields.values():
        item: Any = getattr(field, "item", None)
        if item is None:
            continue
        item_fields: Mapping[str, Any] | None = getattr(item, "fields", None)
        if item_fields is not None and field_name in item_fields:
            return item_fields[field_name]
        item_arms: Mapping[str, Any] | None = getattr(item, "arms", None)
        if item_arms is not None:
            for arm in item_arms.values():
                arm_fields: Mapping[str, Any] | None = getattr(arm, "fields", None)
                if arm_fields is not None and field_name in arm_fields:
                    return arm_fields[field_name]
    return None


def _validate_options_coverage(spec: LogicalSpec, dfns: AnyFileSpecs) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for cname, comp in sorted(dfns.components.items()):
        opt_block = (comp.blocks or {}).get("options")
        if opt_block is None:
            continue
        for opt_name in opt_block.fields:
            if opt_name not in spec.options.options:
                issues.append(
                    ValidationIssue(
                        check="option_coverage",
                        subject=f"{cname}.options.{opt_name}",
                        message=f"Option {opt_name!r} is missing from logical/options.toml",
                    )
                )
    return issues


def _validate_models(spec: LogicalSpec, dfns: AnyFileSpecs) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    dfns_models = {n for n, c in dfns.components.items() if c.type == "model"}
    for mname in sorted(dfns_models - set(spec.simulation.models)):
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
        if mname not in dfns.components:
            issues.append(
                ValidationIssue(
                    check="model_metadata",
                    subject=mname,
                    message=f"Model {mname!r} in simulation.toml does not exist in DFNs",
                )
            )
            continue
        if mspec.solution is not None and mspec.solution not in dfns.components:
            issues.append(
                ValidationIssue(
                    check="model_metadata",
                    subject=mname,
                    message=f"Solution {mspec.solution!r} does not exist in DFNs",
                )
            )
        for dis_name in mspec.discretizations:
            if dis_name not in dfns.components:
                issues.append(
                    ValidationIssue(
                        check="model_metadata",
                        subject=f"{mname}.{dis_name}",
                        message=f"Discretization {dis_name!r} does not exist in DFNs",
                    )
                )
    return issues


def _validate_roles(spec: LogicalSpec, dfns: AnyFileSpecs) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for rname, rspec in sorted(spec.roles.roles.items()):
        for cname, impl in sorted(rspec.implementations.items()):
            comp = dfns.components.get(cname)
            if comp is None:
                issues.append(
                    ValidationIssue(
                        check="role_component",
                        subject=f"{rname}.{cname}",
                        message=f"Component {cname!r} does not exist in DFNs",
                    )
                )
                continue
            opt_fields = (comp.blocks or {}).get("options") or None
            opt_names = set(opt_fields.fields) if opt_fields is not None else set()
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
                    is_str_array = (
                        getattr(target, "type", None) == "array"
                        and getattr(target, "dtype", None) == "string"
                    )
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
                visible_dims = dfns.input_dims(cname)
                if impl.bound not in visible_dims:
                    issues.append(
                        ValidationIssue(
                            check="role_bound",
                            subject=f"{rname}.{cname}",
                            message=f"Bound dimension {impl.bound!r} is not visible in {cname}",
                        )
                    )
            elif impl.kind == "ncpl":
                if "ncpl" not in dfns.input_dims(cname):
                    issues.append(
                        ValidationIssue(
                            check="role_ncpl",
                            subject=f"{rname}.{cname}",
                            message=f"Component {cname!r} does not see 'ncpl' dimension",
                        )
                    )
            elif impl.kind == "observations":
                if not comp.observations:
                    issues.append(
                        ValidationIssue(
                            check="role_observations",
                            subject=f"{rname}.{cname}",
                            message=f"Component {cname!r} declares no [observations] table",
                        )
                    )

    obs_role = spec.roles.roles.get("observable")
    if obs_role is not None:
        dfn_observable = {n for n, c in dfns.components.items() if c.observations}
        role_observable = set(obs_role.implementations)
        for missing in sorted(dfn_observable - role_observable):
            issues.append(
                ValidationIssue(
                    check="role_observations",
                    subject=f"observable.{missing}",
                    message=(
                        f"Component {missing!r} declares [observations] but is missing from "
                        "logical/roles.toml [roles.observable]"
                    ),
                )
            )
    return issues


def _validate_concepts(spec: LogicalSpec, dfns: AnyFileSpecs) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for cname, concept in sorted(spec.concepts.items()):
        variant_comps: list[AnyComponent] = []
        for variant in concept.variants:
            comp = dfns.components.get(variant.component)
            if comp is None:
                issues.append(
                    ValidationIssue(
                        check="concept_variant",
                        subject=f"{cname}.{variant.component}",
                        message=f"Variant component {variant.component!r} does not exist in DFNs",
                    )
                )
                continue
            variant_comps.append(comp)
            if variant.discriminator is not None and _IDENT_RE.match(variant.discriminator):
                opt_block = (comp.blocks or {}).get("options")
                opt_names = set(opt_block.fields) if opt_block is not None else set()
                if variant.discriminator not in opt_names:
                    issues.append(
                        ValidationIssue(
                            check="concept_discriminator",
                            subject=f"{cname}.{variant.component}",
                            message=(
                                f"Discriminator option {variant.discriminator!r} is not in "
                                f"{variant.component}'s options block"
                            ),
                        )
                    )

        all_variant_opts: set[str] = set()
        for comp in variant_comps:
            opt_block = (comp.blocks or {}).get("options")
            if opt_block is not None:
                all_variant_opts.update(opt_block.fields)

        for lens in concept.layout_lenses:
            if lens.option not in all_variant_opts:
                issues.append(
                    ValidationIssue(
                        check="concept_lens_option",
                        subject=f"{cname}.{lens.option}",
                        message=(
                            f"Layout lens option {lens.option!r} does not appear in any variant "
                            f"of concept {cname!r}"
                        ),
                    )
                )
            for other in lens.spans_components:
                if other not in dfns.components:
                    issues.append(
                        ValidationIssue(
                            check="concept_lens_span",
                            subject=f"{cname}.{lens.option}",
                            message=f"Spanned component {other!r} does not exist in DFNs",
                        )
                    )

        for derived in concept.derived_attrs:
            if derived.option not in all_variant_opts:
                issues.append(
                    ValidationIssue(
                        check="concept_derived_option",
                        subject=f"{cname}.{derived.name}",
                        message=(
                            f"Derived attribute option {derived.option!r} does not appear in any "
                            f"variant of concept {cname!r}"
                        ),
                    )
                )
    return issues


def _target_entities_for_file(
    file_field: Any, parent: AnyComponent, dfns: AnyFileSpecs
) -> set[str]:
    """Infer the Layer 1 entity name(s) that a binding File field can target."""
    if file_field.component is None:
        return set()
    children = dfns.children(parent.name)
    matched = [c for c in children.values() if admits(file_field.component, c)]  # type: ignore[arg-type]
    return {infer_entity(c) for c in matched}


def _validate_hosts(spec: LogicalSpec, dfns: AnyFileSpecs) -> list[ValidationIssue]:
    """Validate ``File.hosts`` mappings against enclosing records and ``simulation.toml``."""
    issues: list[ValidationIssue] = []
    for cname, comp in sorted(dfns.components.items()):
        for bname, block in (comp.blocks or {}).items():
            for rec_name, siblings, file_field in _iter_files_in_records(block.fields):
                hosts: dict[str, str] | None = getattr(file_field, "hosts", None)
                if not hosts:
                    continue
                target_entities = _target_entities_for_file(file_field, comp, dfns)
                if not target_entities:
                    issues.append(
                        ValidationIssue(
                            check="hosts_target",
                            subject=f"{cname}.{bname}.{file_field.name}",
                            message="File field declares hosts but matches no child entity",
                        )
                    )
                    continue
                for child_attr, sibling_name in hosts.items():
                    if sibling_name not in siblings:
                        issues.append(
                            ValidationIssue(
                                check="hosts_sibling",
                                subject=f"{cname}.{bname}.{file_field.name}",
                                message=(
                                    f"hosts maps {child_attr!r} to unknown sibling "
                                    f"{sibling_name!r} in record {rec_name!r}"
                                ),
                            )
                        )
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


def _validate_cellid_models(spec: LogicalSpec, dfns: AnyFileSpecs) -> list[ValidationIssue]:
    """Validate ``cellid.model`` against ``Exchange`` arrows in ``simulation.toml``."""
    if not isinstance(dfns, Mf6FileSpecs):
        return []
    exchange_entity = spec.simulation.entities.get("exchange")
    valid_arrows = set(exchange_entity.arrows) if exchange_entity is not None else set()
    issues: list[ValidationIssue] = []
    for cname, comp in sorted(dfns.components.items()):
        is_exchange = infer_entity(comp) == "exchange"
        parents = [comp.parent] if isinstance(comp.parent, str) else list(comp.parent or [])
        has_exchange_parent = any(
            (pcomp := dfns.components.get(p)) is not None and infer_entity(pcomp) == "exchange"
            for p in parents
        )
        two_model = is_exchange or has_exchange_parent
        all_roots: list[tuple[str, Any]] = [
            (bname, f) for bname, b in (comp.blocks or {}).items() for f in b.fields.values()
        ] + [("observations", f) for f in (comp.observations or {}).values()]
        for scope_name, root in all_roots:
            for field in _iter_subfields(root):
                is_cid = getattr(field, "type", None) == "cellid" or (
                    getattr(field, "type", None) == "array"
                    and getattr(field, "dtype", None) == "cellid"
                )
                if not is_cid:
                    continue
                model_ref: str | None = getattr(field, "model", None)
                if model_ref is None:
                    continue
                if model_ref not in valid_arrows:
                    issues.append(
                        ValidationIssue(
                            check="cellid_model",
                            subject=f"{cname}.{scope_name}.{field.name}",
                            message=(
                                f"cellid model {model_ref!r} is not an Exchange arrow in "
                                f"simulation.toml ({sorted(valid_arrows)!r})"
                            ),
                        )
                    )
                if not two_model:
                    issues.append(
                        ValidationIssue(
                            check="cellid_model",
                            subject=f"{cname}.{scope_name}.{field.name}",
                            message=(
                                f"cellid model {model_ref!r} is only valid on exchange "
                                "components or exchange subpackages"
                            ),
                        )
                    )
    return issues


def validate_logical(spec: LogicalSpec, dfns: AnyFileSpecs | None = None) -> list[ValidationIssue]:
    """Validate ``spec`` statically, including cross-layer checks against ``dfns`` if provided."""
    issues: list[ValidationIssue] = []
    if dfns is None:
        return issues
    issues.extend(_validate_options_coverage(spec, dfns))
    issues.extend(_validate_models(spec, dfns))
    issues.extend(_validate_roles(spec, dfns))
    issues.extend(_validate_concepts(spec, dfns))
    issues.extend(_validate_hosts(spec, dfns))
    issues.extend(_validate_cellid_models(spec, dfns))
    return issues


def check_logical_strict(spec: LogicalSpec, dfns: AnyFileSpecs | None = None) -> None:
    """Raise ``ValueError`` if ``validate_logical`` reports any issues."""
    issues = validate_logical(spec, dfns)
    if issues:
        lines = [f"- [{i.check}] {i.subject}: {i.message}" for i in issues]
        raise ValueError(
            f"Logical specification validation failed ({len(issues)} issues):\n" + "\n".join(lines)
        )
