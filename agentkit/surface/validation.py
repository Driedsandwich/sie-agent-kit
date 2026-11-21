"""Small, strict JSON Schema validator; no coercion or third-party imports."""
from __future__ import annotations

import math
from typing import Any, Mapping


class ValidationError(ValueError):
    """An argument does not satisfy the advertised schema."""


def check_json(value: Any, path: str = "arguments") -> None:
    if value is None or type(value) in (str, bool, int):
        return
    if type(value) is float and math.isfinite(value):
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            check_json(item, f"{path}[{index}]")
        return
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        for key, item in value.items():
            check_json(item, f"{path}.{key}")
        return
    raise ValidationError(f"{path}: expected a finite JSON value")


def _matches(value: Any, kind: str) -> bool:
    return {
        "object": isinstance(value, dict), "array": isinstance(value, list),
        "string": isinstance(value, str), "boolean": type(value) is bool,
        "null": value is None,
        "number": type(value) in (int, float),
        "integer": type(value) is int or (type(value) is float and value.is_integer()),
    }.get(kind, False)


def _equal(left: Any, right: Any) -> bool:
    # JSON booleans are not numbers, including inside enum objects/arrays.
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_equal(left[k], right[k]) for k in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_equal(a, b) for a, b in zip(left, right))
    return left == right


def validate(value: Any, schema: Mapping[str, Any] | bool, path: str = "arguments") -> None:
    """Types, objects, arrays, enum, numeric bounds, length/item/property bounds.

    `minimum`/`maximum` are JSON Schema bounds; `min`/`max` are also accepted
    as numeric shorthand. Defaults and descriptive annotations do not mutate
    arguments. Unsupported validation keywords are rejected at registration.
    """
    if schema is True:
        return
    if schema is False:
        raise ValidationError(f"{path}: value is not allowed")
    kinds = schema.get("type")
    if kinds is not None:
        kinds = [kinds] if isinstance(kinds, str) else kinds
        if not any(_matches(value, kind) for kind in kinds):
            raise ValidationError(f"{path}: expected {' or '.join(kinds)}")
    if "enum" in schema and not any(_equal(value, item) for item in schema["enum"]):
        raise ValidationError(f"{path}: value is not in enum")
    if type(value) in (int, float):
        for key, passes in (
            ("minimum", lambda bound: value >= bound), ("maximum", lambda bound: value <= bound),
            ("min", lambda bound: value >= bound), ("max", lambda bound: value <= bound),
            ("exclusiveMinimum", lambda bound: value > bound),
            ("exclusiveMaximum", lambda bound: value < bound),
        ):
            if key in schema and not passes(schema[key]):
                raise ValidationError(f"{path}: violates {key}")
    for kind, lower, upper in ((str, "minLength", "maxLength"),
                               (list, "minItems", "maxItems"),
                               (dict, "minProperties", "maxProperties")):
        if isinstance(value, kind):
            if lower in schema and len(value) < schema[lower]:
                raise ValidationError(f"{path}: violates {lower}")
            if upper in schema and len(value) > schema[upper]:
                raise ValidationError(f"{path}: violates {upper}")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                raise ValidationError(f"{path}.{key}: required field missing")
        properties = schema.get("properties", {})
        for key, item in value.items():
            validate(item, properties.get(key, schema.get("additionalProperties", True)),
                     f"{path}.{key}")
    if isinstance(value, list) and "items" in schema:
        for index, item in enumerate(value):
            validate(item, schema["items"], f"{path}[{index}]")


def check_schema(schema: Any) -> None:
    """Fail closed instead of silently ignoring unsupported constraints."""
    if type(schema) is bool:
        return
    if not isinstance(schema, dict):
        raise ValueError("schema must be an object or boolean")
    annotations = {"title", "description", "default", "examples", "$schema", "$id"}
    supported = {"type", "properties", "required", "additionalProperties", "items", "enum",
                 "minimum", "maximum", "min", "max", "exclusiveMinimum", "exclusiveMaximum",
                 "minLength", "maxLength", "minItems", "maxItems", "minProperties", "maxProperties"}
    if schema.keys() - supported - annotations:
        raise ValueError("unsupported schema keyword: " + ", ".join(sorted(schema.keys() - supported - annotations)))
    kinds = schema.get("type", [])
    kinds = [kinds] if isinstance(kinds, str) else kinds
    if not isinstance(kinds, list) or any(k not in {"object", "array", "string", "integer", "number", "boolean", "null"} for k in kinds):
        raise ValueError("invalid schema type")
    if "required" in schema and (not isinstance(schema["required"], list) or
                                  not all(isinstance(k, str) for k in schema["required"])):
        raise ValueError("required must be an array of field names")
    if "enum" in schema and (not isinstance(schema["enum"], list) or not schema["enum"]):
        raise ValueError("enum must be a nonempty array")
    for key in supported - {"type", "properties", "required", "additionalProperties", "items", "enum"}:
        if key in schema:
            bound = schema[key]
            if type(bound) not in (int, float):
                raise ValueError(f"{key} must be numeric")
            if key.endswith(("Length", "Items", "Properties")) and (type(bound) is not int or bound < 0):
                raise ValueError(f"{key} must be a nonnegative integer")
    properties = schema.get("properties", {})
    if not isinstance(properties, dict):
        raise ValueError("properties must be an object")
    for child in properties.values():
        check_schema(child)
    for key in ("items", "additionalProperties"):
        if key in schema:
            check_schema(schema[key])
