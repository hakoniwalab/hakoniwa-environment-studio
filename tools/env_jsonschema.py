"""Validate Environment Studio inputs with the repository's JSON Schemas."""

from __future__ import annotations

import functools
import json
from pathlib import Path
import re

from jsonschema import Draft202012Validator

from env_diagnostics import Diagnostic, DiagnosticError


ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ROOT / "schemas"


@functools.lru_cache(maxsize=None)
def validator(name: str) -> Draft202012Validator:
    schema = json.loads((SCHEMAS / name).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _path(parts, prefix: str) -> str:
    result = prefix
    for part in parts:
        if isinstance(part, int):
            result += f"[{part}]"
        else:
            result += ("." if result else "") + str(part)
    return result


def _code(error) -> str:
    if error.validator == "required":
        return "missing_field"
    if error.validator in ("additionalProperties", "unevaluatedProperties"):
        return "unknown_field"
    if error.validator == "enum":
        return "wrong_schema" if list(error.absolute_path) == ["schema"] else "not_one_of"
    if error.validator == "const":
        return "wrong_schema" if list(error.absolute_path) == ["schema"] else "not_one_of"
    if error.validator in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
                           "minItems", "maxItems", "minLength", "maxLength"):
        return "out_of_range"
    return "wrong_type"


def _diagnostics(error, prefix: str) -> list[Diagnostic]:
    path = _path(error.absolute_path, prefix)
    if error.validator == "required":
        missing = re.findall(r"'([^']+)'", error.message)
        return [Diagnostic(_path([*error.absolute_path, name], prefix), "missing_field",
                           f"{name!r} is required by the schema", expected=name)
                for name in missing]
    if error.validator in ("additionalProperties", "unevaluatedProperties"):
        names = re.findall(r"'([^']+)'", error.message)
        expected = sorted(error.schema.get("properties", {}))
        return [Diagnostic(_path([*error.absolute_path, name], prefix), "unknown_field",
                           f"{name!r} is not a field here", expected=expected, actual=name)
                for name in names]
    expected = error.validator_value
    return [Diagnostic(path, _code(error), error.message, expected=expected, actual=error.instance)]


def validate(instance, schema_name: str, *, path: str = "") -> None:
    """Raise the usual machine-readable diagnostics for every schema error."""
    errors = sorted(validator(schema_name).iter_errors(instance),
                    key=lambda item: (list(item.absolute_path), item.validator, item.message))
    if not errors:
        return
    diagnostics = []
    for error in errors:
        diagnostics.extend(_diagnostics(error, path))
    raise DiagnosticError(diagnostics)
