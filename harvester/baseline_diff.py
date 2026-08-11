"""Deterministic baseline diffs for harvested OpenAPI output.

This module compares two OpenAPI documents at operation level and retains one
successful site snapshot for ``run.py <config> --update``. It deliberately keeps
contract changes separate from descriptive documentation changes so a parameter
addition cannot be hidden by an unchanged operation list.
"""
import copy
import json
import os
import tempfile


HTTP_METHODS = {
    "get", "put", "post", "delete", "options", "head", "patch", "trace",
}
SNAPSHOT_VERSION = 1
SNAPSHOT_DIRNAME = ".baseline"
SNAPSHOT_FILENAME = "snapshot.json"
CHANGES_FILENAME = "changes-report.json"

_OPERATION_KEYS = {"parameters", "requestBody", "responses"}
_DOC_KEYS = {"summary", "description", "title", "externalDocs", "example", "examples"}
_CANONICAL_SET_KEYS = {"required", "enum", "type"}


def _site_out_dir(root, out):
    return os.path.dirname(os.path.join(root, out["openapi"]))


def snapshot_path(root, out):
    return os.path.join(_site_out_dir(root, out), SNAPSHOT_DIRNAME, SNAPSHOT_FILENAME)


def changes_report_path(root, out):
    return os.path.join(_site_out_dir(root, out), CHANGES_FILENAME)


def _atomic_json(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".tmp-", suffix=".json",
                                     dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _load_snapshot(path):
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        snapshot = json.load(f)
    if not isinstance(snapshot, dict):
        raise ValueError("baseline snapshot must be a JSON object")
    if snapshot.get("version") != SNAPSHOT_VERSION:
        raise ValueError(
            f"unsupported baseline snapshot version: {snapshot.get('version')!r}")
    if not isinstance(snapshot.get("openapi"), dict):
        raise ValueError("baseline snapshot is missing an OpenAPI object")
    pages = snapshot.get("pages")
    if pages is not None and (
            not isinstance(pages, list) or not all(isinstance(p, str) for p in pages)):
        raise ValueError("baseline snapshot pages must be a list of filenames or null")
    return snapshot


def _pointer(root, ref):
    node = root
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or part not in node:
            raise ValueError(f"local $ref does not resolve: {ref}")
        node = node[part]
    return node


def _resolve_local_refs(value, root, seen=None):
    """Return a copy with local refs expanded once per ref chain.

    Circular schemas retain their final ``$ref`` marker so comparison terminates
    while still reporting a changed reference target when its non-circular part
    changes.
    """
    seen = seen or set()
    if isinstance(value, list):
        return [_resolve_local_refs(item, root, seen) for item in value]
    if not isinstance(value, dict):
        return copy.deepcopy(value)

    ref = value.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        if ref in seen:
            return {"$ref": ref}
        target = _resolve_local_refs(_pointer(root, ref), root, seen | {ref})
        if not isinstance(target, dict):
            return target
        merged = dict(target)
        for key, item in value.items():
            if key != "$ref":
                merged[key] = _resolve_local_refs(item, root, seen)
        return merged
    return {
        key: _resolve_local_refs(item, root, seen)
        for key, item in value.items()
    }


def _canonical(value, key=None):
    if isinstance(value, dict):
        return {name: _canonical(value[name], name) for name in sorted(value)}
    if isinstance(value, list):
        items = [_canonical(item) for item in value]
        if key in _CANONICAL_SET_KEYS:
            return sorted(items, key=lambda item: json.dumps(
                item, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        return items
    return value


def _contract(value):
    if isinstance(value, list):
        return [_contract(item) for item in value]
    if not isinstance(value, dict):
        return copy.deepcopy(value)
    return _canonical({
        key: _contract(item)
        for key, item in value.items()
        if key not in _DOC_KEYS
    })


def _documentation(value):
    if isinstance(value, list):
        items = [_documentation(item) for item in value]
        return [item for item in items if item not in ({}, [])]
    if not isinstance(value, dict):
        return {}
    result = {}
    for key, item in value.items():
        if key in _DOC_KEYS:
            result[key] = _canonical(item, key)
            continue
        nested = _documentation(item)
        if nested not in ({}, []):
            result[key] = nested
    return _canonical(result)


def _mapping_diff(old, new):
    old = old or {}
    new = new or {}
    def entry(key, value):
        item = {"key": key, "value": value}
        if isinstance(value, dict):
            for field in ("name", "in"):
                if field in value:
                    item[field] = value[field]
        return item

    added = [entry(key, new[key]) for key in sorted(set(new) - set(old))]
    removed = [entry(key, old[key]) for key in sorted(set(old) - set(new))]
    modified = [
        {
            **entry(key, new[key]),
            "old": old[key],
            "new": new[key],
        }
        for key in sorted(set(old) & set(new))
        if old[key] != new[key]
    ]
    if not (added or removed or modified):
        return None
    return {"added": added, "removed": removed, "modified": modified}


def _value_diff(old, new):
    if old == new:
        return None
    return {"old": old, "new": new}


def _parameter_key(parameter):
    return f"{parameter.get('in', '')}:{parameter.get('name', '')}"


def _effective_parameters(path_item, operation, root):
    values = {}
    for source in (path_item.get("parameters", []), operation.get("parameters", [])):
        for parameter in source or []:
            resolved = _resolve_local_refs(parameter, root)
            values[_parameter_key(resolved)] = resolved
    return values


def _operation_index(doc):
    result = {}
    for path, path_item in (doc.get("paths") or {}).items():
        if not isinstance(path_item, dict):
            continue
        for method, operation in path_item.items():
            if method.lower() not in HTTP_METHODS or not isinstance(operation, dict):
                continue
            result[(str(path), method.upper())] = (path_item, operation)
    return result


def _operation_brief(operation, root):
    operation = _resolve_local_refs(operation, root)
    return {
        "operation_id": operation.get("operationId"),
        "summary": operation.get("summary", ""),
    }


def _section_diff(old, new, old_root, new_root, docs=False):
    transform = _documentation if docs else _contract
    old_value = (transform(_resolve_local_refs(old, old_root))
                 if old is not None else None)
    new_value = (transform(_resolve_local_refs(new, new_root))
                 if new is not None else None)
    return _value_diff(old_value, new_value)


def _operation_diff(old_path_item, old_operation, old_root,
                    new_path_item, new_operation, new_root):
    old_operation = _resolve_local_refs(old_operation, old_root)
    new_operation = _resolve_local_refs(new_operation, new_root)

    old_parameters = _effective_parameters(old_path_item, old_operation, old_root)
    new_parameters = _effective_parameters(new_path_item, new_operation, new_root)
    old_responses = old_operation.get("responses") or {}
    new_responses = new_operation.get("responses") or {}

    old_contract_meta = {
        key: _contract(value)
        for key, value in old_operation.items()
        if key not in _OPERATION_KEYS and key not in _DOC_KEYS
    }
    new_contract_meta = {
        key: _contract(value)
        for key, value in new_operation.items()
        if key not in _OPERATION_KEYS and key not in _DOC_KEYS
    }
    old_doc_meta = {
        key: _canonical(value)
        for key, value in old_operation.items() if key in _DOC_KEYS
    }
    new_doc_meta = {
        key: _canonical(value)
        for key, value in new_operation.items() if key in _DOC_KEYS
    }

    contract, documentation = {}, {}
    operation_contract = _mapping_diff(old_contract_meta, new_contract_meta)
    if operation_contract:
        contract["operation"] = operation_contract
    operation_docs = _mapping_diff(old_doc_meta, new_doc_meta)
    if operation_docs:
        documentation["operation"] = operation_docs

    parameter_contract = _mapping_diff(
        {key: _contract(value) for key, value in old_parameters.items()},
        {key: _contract(value) for key, value in new_parameters.items()},
    )
    if parameter_contract:
        contract["parameters"] = parameter_contract
    parameter_docs = _mapping_diff(
        {key: _documentation(value) for key, value in old_parameters.items()},
        {key: _documentation(value) for key, value in new_parameters.items()},
    )
    if parameter_docs:
        documentation["parameters"] = parameter_docs

    request_contract = _section_diff(
        old_operation.get("requestBody"), new_operation.get("requestBody"),
        old_root, new_root, docs=False)
    if request_contract:
        contract["request_body"] = request_contract
    request_docs = _section_diff(
        old_operation.get("requestBody"), new_operation.get("requestBody"),
        old_root, new_root, docs=True)
    if request_docs:
        documentation["request_body"] = request_docs

    response_contract = _mapping_diff(
        {
            key: _contract(_resolve_local_refs(value, old_root))
            for key, value in old_responses.items()
        },
        {
            key: _contract(_resolve_local_refs(value, new_root))
            for key, value in new_responses.items()
        },
    )
    if response_contract:
        contract["responses"] = response_contract
    response_docs = _mapping_diff(
        {
            key: _documentation(_resolve_local_refs(value, old_root))
            for key, value in old_responses.items()
        },
        {
            key: _documentation(_resolve_local_refs(value, new_root))
            for key, value in new_responses.items()
        },
    )
    if response_docs:
        documentation["responses"] = response_docs

    return contract, documentation


def _page_changes(old_pages, new_pages):
    if old_pages is None or new_pages is None:
        return {"available": False, "added": [], "removed": []}
    old_names, new_names = set(old_pages), set(new_pages)
    return {
        "available": True,
        "added": sorted(new_names - old_names),
        "removed": sorted(old_names - new_names),
    }


def _summary(operations, pages):
    operation_summary = {
        "added": len(operations["added"]),
        "removed": len(operations["removed"]),
        "modified": len(operations["modified"]),
        "contract_modified": sum(
            1 for item in operations["modified"] if item["contract"]),
        "documentation_modified": sum(
            1 for item in operations["modified"] if item["documentation"]),
    }
    page_summary = {
        "available": pages["available"],
        "added": len(pages["added"]),
        "removed": len(pages["removed"]),
    }
    total = (operation_summary["added"] + operation_summary["removed"] +
             operation_summary["modified"] + page_summary["added"] +
             page_summary["removed"])
    return {
        "operations": operation_summary,
        "pages": page_summary,
        "total_changes": total,
    }


def compare(old_doc, new_doc, old_pages=None, new_pages=None):
    """Compare OpenAPI documents and optionally their active Markdown page lists."""
    old_index, new_index = _operation_index(old_doc), _operation_index(new_doc)
    added, removed, modified = [], [], []
    for path, method in sorted(set(new_index) - set(old_index)):
        _, operation = new_index[(path, method)]
        item = {"path": path, "method": method}
        item.update(_operation_brief(operation, new_doc))
        added.append(item)
    for path, method in sorted(set(old_index) - set(new_index)):
        _, operation = old_index[(path, method)]
        item = {"path": path, "method": method}
        item.update(_operation_brief(operation, old_doc))
        removed.append(item)
    for path, method in sorted(set(old_index) & set(new_index)):
        old_path_item, old_operation = old_index[(path, method)]
        new_path_item, new_operation = new_index[(path, method)]
        contract, documentation = _operation_diff(
            old_path_item, old_operation, old_doc,
            new_path_item, new_operation, new_doc)
        if contract or documentation:
            item = {"path": path, "method": method}
            item.update(_operation_brief(new_operation, new_doc))
            item["contract"] = contract
            item["documentation"] = documentation
            modified.append(item)

    operations = {"added": added, "removed": removed, "modified": modified}
    pages = _page_changes(old_pages, new_pages)
    return {
        "version": 1,
        "baseline_available": True,
        "operations": operations,
        "pages": pages,
        "summary": _summary(operations, pages),
    }


def _new_baseline_result(pages):
    operations = {"added": [], "removed": [], "modified": []}
    page_changes = _page_changes(None, pages)
    return {
        "version": 1,
        "status": "baseline_created",
        "baseline_available": False,
        "operations": operations,
        "pages": page_changes,
        "summary": _summary(operations, page_changes),
    }


def _status_result(status, reason, pages):
    operations = {"added": [], "removed": [], "modified": []}
    page_changes = _page_changes(None, pages)
    result = {
        "version": 1,
        "status": status,
        "baseline_available": False,
        "reason": reason,
        "operations": operations,
        "pages": page_changes,
        "summary": _summary(operations, page_changes),
    }
    return result


def write_status(root, out, status, reason, pages=None):
    result = _status_result(status, reason, pages)
    _atomic_json(changes_report_path(root, out), result)
    return result


def record(root, out, doc, pages=None):
    """Write a change report and atomically advance the successful baseline."""
    snapshot = _load_snapshot(snapshot_path(root, out))
    if snapshot is None:
        result = _new_baseline_result(pages)
    else:
        result = compare(snapshot["openapi"], doc, snapshot.get("pages"), pages)
        result["status"] = "compared"
    _atomic_json(changes_report_path(root, out), result)
    _atomic_json(snapshot_path(root, out), {
        "version": SNAPSHOT_VERSION,
        "openapi": doc,
        "pages": sorted(pages) if pages is not None else None,
    })
    return result
