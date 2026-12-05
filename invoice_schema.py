"""Read the organizer's invoice schema and check fields used in the decision corpus."""
from datetime import date
import math


def resolve(schema, node):
    while "$ref" in node:
        ref = node["$ref"]
        if not ref.startswith("#/$defs/") or "/" in ref.removeprefix("#/$defs/"):
            raise ValueError("Only local organizer schema definitions are supported.")
        node = schema["$defs"][ref.removeprefix("#/$defs/")]
    return node


def leaves(schema, node, prefix=""):
    for key, child in resolve(schema, node)["properties"].items():
        path = f"{prefix}.{key}" if prefix else key
        child = resolve(schema, child)
        if child.get("type") == "object":
            yield from leaves(schema, child, path)
        else:
            yield path, child


def allowed(schema, node, value):
    node = resolve(schema, node)
    if "anyOf" in node:
        return any(allowed(schema, part, value) for part in node["anyOf"])
    if "enum" in node and value not in node["enum"]:
        return False
    kind = node.get("type")
    if kind == "number":
        return type(value) in (int, float) and math.isfinite(value)
    if kind == "null":
        return value is None
    if kind == "string" and isinstance(value, str):
        if node.get("format") == "date":
            try:
                return date.fromisoformat(value).isoformat() == value
            except ValueError:
                return False
        return len(value) <= 4096
    return False


def check(schema, node, record):
    node = resolve(schema, node)
    if node.get("type") != "object":
        if not allowed(schema, node, record):
            raise ValueError("Invalid organizer field type or value.")
        return
    properties = node["properties"]
    if not isinstance(record, dict) or record.keys() - properties.keys():
        raise ValueError("Unexpected organizer extraction fields.")
    for key, value in record.items():
        check(schema, properties[key], value)


def printed(record, path):
    value = record
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def ledger_fields(record):
    """Optional organizer keys need nullable placeholders for read-only ledger comparisons."""
    return {
        "issuer": {"name": printed(record, "issuer.name"), "uid": printed(record, "issuer.uid")},
        "payment": {"iban": printed(record, "payment.iban")},
        "number": record.get("number"), "issued_on": record.get("issued_on"),
    }
