#!/usr/bin/env python
"""Export and compare PAP's deterministic OpenAPI contracts."""
from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent.parent
METHODS = ("get", "post", "put", "patch", "delete", "head", "options", "trace")
SEVERITIES = ("compatible", "review", "breaking")


def normalized_json(document: dict) -> str:
    return json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def current_openapi() -> dict:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from server.main import app
    return copy.deepcopy(app.openapi())


def _load(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _resolve(schema: Any, document: dict) -> Any:
    seen = set()
    while isinstance(schema, dict) and "$ref" in schema:
        reference = schema["$ref"]
        if not reference.startswith("#/") or reference in seen:
            return schema
        seen.add(reference)
        target: Any = document
        for part in reference[2:].split("/"):
            target = target[part.replace("~1", "/").replace("~0", "~")]
        schema = target
    return schema


def _shape(schema: Any, document: dict, seen: tuple[str, ...] = ()) -> Any:
    reference = schema.get("$ref") if isinstance(schema, dict) else None
    if reference:
        if reference in seen:
            return {"recursive": True}
        seen = (*seen, reference)
    schema = _resolve(schema, document)
    if not isinstance(schema, dict):
        return schema
    if "anyOf" in schema or "oneOf" in schema:
        keyword = "anyOf" if "anyOf" in schema else "oneOf"
        variants = [_shape(item, document, seen) for item in schema[keyword]]
        return {keyword: sorted(variants, key=_stable)}
    if "allOf" in schema:
        return {"allOf": [_shape(item, document, seen) for item in schema["allOf"]]}
    result = {key: schema[key] for key in ("type", "format", "const", "nullable")
              if key in schema}
    if "type" not in result:
        if "properties" in schema:
            result["type"] = "object"
        elif "items" in schema:
            result["type"] = "array"
    if "items" in schema:
        result["items"] = _shape(schema["items"], document, seen)
    if isinstance(schema.get("additionalProperties"), dict):
        result["additionalProperties"] = _shape(
            schema["additionalProperties"], document, seen)
    return result


def _stable(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _values(schema: dict) -> set[str]:
    return {_stable(value) for value in schema.get("enum", [])}


def _unspecified_object(schema: dict) -> bool:
    return (schema.get("type") in (None, "object")
            and not schema.get("properties")
            and not schema.get("required")
            and schema.get("additionalProperties") in (None, True)
            and not any(key in schema for key in ("oneOf", "anyOf", "allOf")))


def _object_only_shape(shape: Any) -> bool:
    if isinstance(shape, dict) and "type" in shape:
        return shape["type"] == "object"
    if isinstance(shape, dict):
        variants = shape.get("oneOf", shape.get("anyOf"))
        return bool(variants) and all(_object_only_shape(item) for item in variants)
    return False


class _Comparer:
    def __init__(self, old: dict, new: dict):
        self.old = old
        self.new = new
        self.changes: list[dict[str, str]] = []
        self._active: set[tuple[str, str, str, str]] = set()

    def add(self, severity: str, code: str, path: str, message: str) -> None:
        self.changes.append({
            "severity": severity, "code": code, "path": path, "message": message})

    def compare(self) -> list[dict[str, str]]:
        old_paths = self.old.get("paths", {})
        new_paths = self.new.get("paths", {})
        for route in sorted(old_paths.keys() - new_paths.keys()):
            self.add("breaking", "route_removed", route, "Route removed")
        for route in sorted(new_paths.keys() - old_paths.keys()):
            self.add("compatible", "route_added", route, "Route added")
        for route in sorted(old_paths.keys() & new_paths.keys()):
            self.compare_route(route, old_paths[route], new_paths[route])
        return self.changes

    def compare_route(self, route: str, old: dict, new: dict) -> None:
        old_methods = set(METHODS).intersection(old)
        new_methods = set(METHODS).intersection(new)
        for method in sorted(old_methods - new_methods):
            self.add("breaking", "operation_removed", f"{method.upper()} {route}",
                     "HTTP method removed")
        for method in sorted(new_methods - old_methods):
            self.add("compatible", "operation_added", f"{method.upper()} {route}",
                     "HTTP method added")
        for method in sorted(old_methods & new_methods):
            self.compare_operation(method, route, old[method], new[method])

    def compare_operation(self, method: str, route: str, old: dict, new: dict) -> None:
        operation = f"{method.upper()} {route}"
        old_success = {status for status in old.get("responses", {})
                       if status.startswith("2")}
        new_success = {status for status in new.get("responses", {})
                       if status.startswith("2")}
        for status in sorted(old_success - new_success):
            self.add("breaking", "success_status_removed", f"{operation} {status}",
                     "Success status removed")
        for status in sorted(new_success - old_success):
            self.add("review", "success_status_added", f"{operation} {status}",
                     "New success status requires review")
        for status in sorted(old_success & new_success):
            self.compare_content(
                f"{operation} {status}", old["responses"][status].get("content", {}),
                new["responses"][status].get("content", {}), "response")
        self.compare_request(operation, old.get("requestBody"), new.get("requestBody"))
        self.compare_parameters(operation, old.get("parameters", []),
                                new.get("parameters", []))
        old_events = old.get("x-sse-events")
        new_events = new.get("x-sse-events")
        if old_events != new_events and (old_events is not None or new_events is not None):
            removed = set(old_events or []) - set(new_events or [])
            self.add("breaking" if removed else "review", "sse_events_changed",
                     operation, f"SSE event vocabulary changed: {old_events} -> {new_events}")
        old_errors = old.get("x-error-codes")
        new_errors = new.get("x-error-codes")
        if old_errors != new_errors and (old_errors is not None or new_errors is not None):
            removed = set(old_errors or []) - set(new_errors or [])
            self.add("breaking" if removed else "review", "error_codes_changed",
                     operation, f"Error codes changed: {old_errors} -> {new_errors}")

    def compare_request(self, operation: str, old: dict | None,
                        new: dict | None) -> None:
        if old is None and new is None:
            return
        if old is None:
            severity = "breaking" if new.get("required") else "compatible"
            self.add(severity, "request_body_added", operation, "Request body added")
            if new.get("required"):
                self.add("breaking", "request_required_added", operation,
                         "New request body is required")
            return
        if new is None:
            self.add("compatible", "request_body_removed", operation,
                     "Request body removed")
            return
        if not old.get("required") and new.get("required"):
            self.add("breaking", "request_required_added", operation,
                     "Request body became required")
        elif old.get("required") and not new.get("required"):
            self.add("compatible", "request_required_removed", operation,
                     "Request body became optional")
        self.compare_content(f"{operation} request", old.get("content", {}),
                             new.get("content", {}), "request")

    def compare_parameters(self, operation: str, old: list, new: list) -> None:
        old_by_key = {(item.get("name"), item.get("in")): item for item in old}
        new_by_key = {(item.get("name"), item.get("in")): item for item in new}
        for key in sorted(old_by_key.keys() - new_by_key.keys()):
            self.add("compatible", "parameter_removed", f"{operation} {key[0]}",
                     "Request parameter removed")
        for key in sorted(new_by_key.keys() - old_by_key.keys()):
            item = new_by_key[key]
            self.add("breaking" if item.get("required") else "compatible",
                     "request_required_added" if item.get("required") else "parameter_added",
                     f"{operation} {key[0]}", "Request parameter added")
        for key in sorted(old_by_key.keys() & new_by_key.keys()):
            before, after = old_by_key[key], new_by_key[key]
            path = f"{operation} parameter {key[0]}"
            if not before.get("required") and after.get("required"):
                self.add("breaking", "request_required_added", path,
                         "Request parameter became required")
            self.compare_schema(before.get("schema", {}), after.get("schema", {}),
                                path, "request")

    def compare_content(self, path: str, old: dict, new: dict, mode: str) -> None:
        for media_type in sorted(old.keys() - new.keys()):
            old_schema = old[media_type].get("schema", {})
            if (mode == "response" and media_type == "application/json"
                    and "text/event-stream" in new
                    and _unspecified_object(_resolve(old_schema, self.old))):
                self.add("review", "media_type_corrected", f"{path} {media_type}",
                         "Unspecified JSON placeholder replaced by the actual SSE contract")
                continue
            self.add("breaking", "media_type_removed", f"{path} {media_type}",
                     "Media type removed")
        for media_type in sorted(new.keys() - old.keys()):
            severity = "review" if media_type == "text/event-stream" else "compatible"
            self.add(severity, "media_type_added", f"{path} {media_type}",
                     "Media type added")
        for media_type in sorted(old.keys() & new.keys()):
            item_path = f"{path} {media_type}"
            old_schema = old[media_type].get("schema", {})
            new_schema = new[media_type].get("schema", {})
            if media_type == "text/event-stream":
                self.compare_sse(item_path, old_schema, new_schema)
            else:
                self.compare_schema(old_schema, new_schema, item_path, mode)

    def compare_sse(self, path: str, old: dict, new: dict) -> None:
        def variants(schema: dict) -> dict[str, dict]:
            result = {}
            for item in schema.get("oneOf", schema.get("anyOf", [])):
                resolved = _resolve(item, self.new if schema is new else self.old)
                event_type = resolved.get("properties", {}).get("type", {})
                names = event_type.get("enum") or (
                    [event_type["const"]] if "const" in event_type else [])
                if names:
                    result[str(names[0])] = item
            return result

        old_variants, new_variants = variants(old), variants(new)
        for event in sorted(old_variants.keys() - new_variants.keys()):
            self.add("breaking", "sse_event_removed", f"{path} {event}",
                     "SSE event removed")
        for event in sorted(new_variants.keys() - old_variants.keys()):
            self.add("review", "sse_events_changed", f"{path} {event}",
                     "SSE event added; spec review required")
        for event in sorted(old_variants.keys() & new_variants.keys()):
            self.compare_schema(old_variants[event], new_variants[event],
                                f"{path} {event}", "response")

    def compare_schema(self, old: Any, new: Any, path: str, mode: str) -> None:
        old_document = self.old
        new_document = self.new
        old_ref = old.get("$ref", "") if isinstance(old, dict) else ""
        new_ref = new.get("$ref", "") if isinstance(new, dict) else ""
        active_key = (old_ref, new_ref, path, mode)
        if active_key in self._active:
            return
        self._active.add(active_key)
        try:
            old = _resolve(old, old_document)
            new = _resolve(new, new_document)
            if not isinstance(old, dict) or not old:
                return
            if not isinstance(new, dict):
                self.add("breaking", "schema_changed", path, "Schema removed or changed")
                return
            old_shape = _shape(old, old_document)
            new_shape = _shape(new, new_document)
            if (mode == "response" and old != new
                    and _unspecified_object(old)
                    and _object_only_shape(new_shape)):
                self.add("compatible", "response_schema_refined", path,
                         "Unspecified legacy object gained a descriptive response schema")
                return
            if old_shape != new_shape:
                self.add("breaking", "schema_changed", path,
                         f"Type/nullability changed: {_stable(old_shape)} -> {_stable(new_shape)}")
                return
            old_enum, new_enum = _values(old), _values(new)
            if old_enum != new_enum:
                if old_enum and not new_enum:
                    self.add("compatible", "enum_constraint_removed", path,
                             "Enum constraint removed")
                elif new_enum and not old_enum:
                    self.add("breaking", "enum_constraint_added", path,
                             "Enum constraint added")
                else:
                    if old_enum - new_enum:
                        self.add("breaking", "enum_values_removed", path,
                                 "Enum values removed")
                    if new_enum - old_enum:
                        self.add("review", "enum_values_added", path,
                                 "Enum values added; consumer review required")
            for keyword in ("oneOf", "anyOf"):
                if keyword in old:
                    old_variants = sorted(
                        old[keyword], key=lambda item: _stable(_shape(item, old_document)))
                    new_variants = sorted(
                        new[keyword], key=lambda item: _stable(_shape(item, new_document)))
                    for index, (before, after) in enumerate(zip(old_variants, new_variants)):
                        self.compare_schema(before, after, f"{path}.{keyword}[{index}]", mode)
            if "allOf" in old:
                for index, (before, after) in enumerate(zip(old["allOf"], new["allOf"])):
                    self.compare_schema(before, after, f"{path}.allOf[{index}]", mode)
            old_properties = old.get("properties", {})
            new_properties = new.get("properties", {})
            old_required = set(old.get("required", []))
            new_required = set(new.get("required", []))
            for name in sorted(old_properties.keys() - new_properties.keys()):
                code = "response_field_removed" if mode == "response" else "request_field_removed"
                severity = "breaking" if mode == "response" else "compatible"
                self.add(severity, code, f"{path}.{name}", "Schema field removed")
            for name in sorted(new_properties.keys() - old_properties.keys()):
                if mode == "response":
                    required = name in new_required
                    self.add("review" if required else "compatible",
                             "response_required_field_added" if required else "response_field_added",
                             f"{path}.{name}", "Response field added")
                else:
                    self.add("compatible", "request_field_added", f"{path}.{name}",
                             "Optional request field added")
            if mode == "request":
                for name in sorted(new_required - old_required):
                    if name in old_properties or name in new_properties:
                        self.add("breaking", "request_required_added", f"{path}.{name}",
                                 "Request field became required or was added as required")
            else:
                for name in sorted(old_required - new_required):
                    self.add("breaking", "response_field_became_optional", f"{path}.{name}",
                             "Required response field became optional")
            for name in sorted(old_properties.keys() & new_properties.keys()):
                self.compare_schema(old_properties[name], new_properties[name],
                                    f"{path}.{name}", mode)
            if "items" in old:
                self.compare_schema(old["items"], new.get("items", {}),
                                    f"{path}[]", mode)
            if isinstance(old.get("additionalProperties"), dict):
                self.compare_schema(old["additionalProperties"],
                                    new.get("additionalProperties", {}),
                                    f"{path}.*", mode)
        finally:
            self._active.discard(active_key)


def compare_openapi(old: dict, new: dict) -> dict:
    changes = _Comparer(old, new).compare()
    counts = {severity: sum(item["severity"] == severity for item in changes)
              for severity in ("breaking", "review", "compatible")}
    status = next((severity for severity in ("breaking", "review")
                   if counts[severity]), "compatible")
    return {"status": status, "counts": counts, "changes": changes}


def _emit(report: dict, json_output: str | None = None) -> None:
    print(f"API contract: {report['status']} "
          f"(breaking={report['counts']['breaking']}, "
          f"review={report['counts']['review']}, "
          f"compatible={report['counts']['compatible']})")
    for item in report["changes"]:
        print(f"[{item['severity']}] {item['code']}: {item['path']} - {item['message']}")
    if json_output:
        output = Path(json_output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(normalized_json(report), encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    export_parser = subparsers.add_parser("export", help="Export the current OpenAPI schema")
    export_parser.add_argument("--output", default="docs/api/openapi.json")
    for command in ("check", "diff"):
        command_parser = subparsers.add_parser(command, help=f"{command} API compatibility")
        if command == "check":
            command_parser.add_argument("--baseline", default="docs/api/openapi.json")
        else:
            command_parser.add_argument("--old", required=True)
            command_parser.add_argument("--new", required=True)
        command_parser.add_argument("--json-output")
    args = parser.parse_args(argv)
    try:
        if args.command == "export":
            output = Path(args.output)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(normalized_json(current_openapi()), encoding="utf-8", newline="\n")
            print(f"Exported {output}")
            return 0
        if args.command == "check":
            old, new = _load(args.baseline), current_openapi()
        else:
            old, new = _load(args.old), _load(args.new)
        report = compare_openapi(old, new)
        _emit(report, args.json_output)
        return 1 if report["status"] in ("breaking", "review") else 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"API contract error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
