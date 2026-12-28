"""Checks tool arguments against their `inputSchema`, for the JSON Schema keywords `TOOLS` uses.

Only MCP goes through here; REST keeps the validation each handler does.
"""


def check(schema: dict, arguments: dict) -> dict:
    """The arguments, ready for the handler. ValueError names the one to fix.

    An optional argument sent as null is passed on: each handler already decides whether that
    means omitted, cleared or invalid.
    """
    properties = schema.get("properties", {})
    missing = [name for name in schema.get("required", []) if arguments.get(name) is None]
    if missing:
        raise ValueError(f"Missing required argument: {', '.join(missing)}")
    _reject_unknown(properties, arguments, "argument")
    arguments = {
        name: value
        for name, value in arguments.items()
        if value != "" or not _blank_means_omitted(schema, name)
    }
    return {
        name: None if value is None else _value(properties[name], value, name)
        for name, value in arguments.items()
    }


def _blank_means_omitted(schema: dict, name: str) -> bool:
    """Form-like clients send "" for a number or list left empty. A blank `expected_revision` is
    still an error: dropping it would switch off the check the caller asked for."""
    kind = schema["properties"][name].get("type")
    return (
        kind in ("integer", "array")
        and name not in schema.get("required", [])
        and name != "expected_revision"
    )


def _reject_unknown(properties: dict, value: dict, what: str) -> None:
    unknown = sorted(value.keys() - properties.keys())
    if unknown:
        accepted = ", ".join(properties) or "none"
        raise ValueError(f"Unknown {what}: {', '.join(unknown)}. Accepted: {accepted}")


def _value(schema: dict, value, path: str):
    if "anyOf" in schema:
        return _any_of(schema["anyOf"], value, path)
    kind = schema.get("type")
    value = _coerce(kind, schema, value)
    if kind is not None and not _is_type(kind, value):
        raise ValueError(f"{path} must be of type {kind}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{path} must be one of: {', '.join(schema['enum'])}")
    if kind == "integer":
        _check_range(schema, value, path)
    elif kind == "string":
        _check_size(schema, len(value), path, "Length", "characters")
    elif kind == "array":
        _check_size(schema, len(value), path, "Items", "items")
        items = schema.get("items", {})
        return [_value(items, item, f"{path}[{i}]") for i, item in enumerate(value)]
    elif kind == "object" and "properties" in schema:
        return _object(schema, value, path)
    return value


def _any_of(options: list[dict], value, path: str):
    if value is None and any(option.get("type") == "null" for option in options):
        return None
    failure = ValueError(f"{path} has an unsupported type")
    for option in options:
        if option.get("type") == "null":
            continue
        try:
            return _value(option, value, path)
        except ValueError as exc:
            failure = exc
    raise failure


def _object(schema: dict, value: dict, path: str) -> dict:
    properties = schema["properties"]
    for name in schema.get("required", []):
        if name not in value:
            raise ValueError(f"Missing required argument: {path}.{name}")
    if schema.get("additionalProperties") is False:
        _reject_unknown(properties, value, f"field in {path}")
    return {
        name: _value(properties.get(name, {}), item, f"{path}.{name}")
        for name, item in value.items()
    }


def _coerce(kind: str | None, schema: dict, value):
    """Models quote numbers and unwrap one-element lists, and that always worked. A quoted
    boolean is refused: "false" used to count as true."""
    if kind == "integer":
        if isinstance(value, str):
            try:
                return int(value)
            except ValueError:
                return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
    elif kind == "string" and isinstance(value, int | float) and not isinstance(value, bool):
        return str(value)
    elif kind == "array" and isinstance(value, str):
        if schema.get("items", {}).get("type") == "string":
            return [value]
    return value


def _is_type(kind: str, value) -> bool:
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, {"string": str, "boolean": bool, "array": list, "object": dict}[kind])


def _check_range(schema: dict, value: int, path: str) -> None:
    if value < schema.get("minimum", value) or value > schema.get("maximum", value):
        low, high = schema.get("minimum"), schema.get("maximum")
        limits = f"between {low} and {high}" if high is not None else f"at least {low}"
        raise ValueError(f"{path} must be {limits}")
    if value <= schema.get("exclusiveMinimum", value - 1):
        raise ValueError(f"{path} must be greater than {schema['exclusiveMinimum']}")


def _check_size(schema: dict, size: int, path: str, suffix: str, unit: str) -> None:
    if size < schema.get(f"min{suffix}", 0):
        raise ValueError(f"{path} must have at least {schema[f'min{suffix}']} {unit}")
    if size > schema.get(f"max{suffix}", size):
        raise ValueError(f"{path} must have at most {schema[f'max{suffix}']} {unit}")
