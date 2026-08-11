import os
import tempfile
import unittest

from harvester import baseline_diff


def _spec(operation):
    return {
        "openapi": "3.1.0",
        "info": {"title": "Test API", "version": "1"},
        "paths": {"/CreateSeal": {"post": operation}},
    }


def _operation(parameters=None, request_schema=None, response_schema=None,
               summary="Create seal", description="Creates a seal"):
    return {
        "summary": summary,
        "description": description,
        "parameters": parameters or [],
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": request_schema or {"type": "object"},
                }
            },
        },
        "responses": {
            "200": {
                "description": "ok",
                "content": {
                    "application/json": {
                        "schema": response_schema or {"type": "object"},
                    }
                },
            }
        },
    }


class BaselineDiffTests(unittest.TestCase):
    def test_same_operation_new_parameter_is_reported_as_modified(self):
        old = _spec(_operation(parameters=[
            {"name": "SealName", "in": "query", "required": True,
             "schema": {"type": "string"}},
        ]))
        new = _spec(_operation(parameters=[
            {"name": "SealName", "in": "query", "required": True,
             "schema": {"type": "string"}},
            {"name": "SubSealType", "in": "query", "required": False,
             "schema": {"type": "string"}},
        ]))

        result = baseline_diff.compare(old, new, ["001_CreateSeal.md"],
                                       ["001_CreateSeal.md"])

        self.assertEqual(result["summary"]["operations"]["modified"], 1)
        modified = result["operations"]["modified"][0]
        self.assertEqual(modified["path"], "/CreateSeal")
        self.assertEqual(modified["method"], "POST")
        self.assertEqual(
            modified["contract"]["parameters"]["added"][0]["name"], "SubSealType")

    def test_contract_and_documentation_changes_are_separate(self):
        old = _spec(_operation(
            parameters=[{"name": "state", "in": "query", "required": False,
                         "description": "old parameter",
                         "schema": {"type": "string"}}],
            request_schema={"type": "object", "properties": {
                "amount": {"type": "integer"}}},
            response_schema={"$ref": "#/components/schemas/Result"},
            summary="Old summary",
        ))
        old["components"] = {"schemas": {
            "Result": {"type": "object", "properties": {
                "code": {"type": "integer", "description": "old code"}}},
        }}
        new = _spec(_operation(
            parameters=[{"name": "state", "in": "query", "required": True,
                         "description": "new parameter",
                         "schema": {"type": "integer"}}],
            request_schema={"type": "object", "properties": {
                "amount": {"type": "number"}}},
            response_schema={"$ref": "#/components/schemas/Result"},
            summary="New summary",
        ))
        new["components"] = {"schemas": {
            "Result": {"type": "object", "properties": {
                "code": {"type": "string", "description": "new code"}}},
        }}

        modified = baseline_diff.compare(old, new)["operations"]["modified"][0]

        self.assertEqual(len(modified["contract"]["parameters"]["modified"]), 1)
        self.assertIn("request_body", modified["contract"])
        self.assertIn("responses", modified["contract"])
        self.assertEqual(modified["documentation"]["operation"]["modified"][0]["key"],
                         "summary")
        self.assertEqual(len(modified["documentation"]["parameters"]["modified"]), 1)
        self.assertIn("responses", modified["documentation"])

    def test_operation_and_page_additions_and_removals_are_reported(self):
        old = {
            "openapi": "3.1.0",
            "info": {"title": "Test API", "version": "1"},
            "paths": {
                "/old": {"get": _operation()},
            },
        }
        new = {
            "openapi": "3.1.0",
            "info": {"title": "Test API", "version": "1"},
            "paths": {
                "/new": {"post": _operation()},
            },
        }

        result = baseline_diff.compare(old, new, ["old.md"], ["new.md"])

        self.assertEqual(result["operations"]["added"][0]["path"], "/new")
        self.assertEqual(result["operations"]["removed"][0]["path"], "/old")
        self.assertEqual(result["pages"]["added"], ["new.md"])
        self.assertEqual(result["pages"]["removed"], ["old.md"])

    def test_snapshot_is_created_then_compared_and_advanced(self):
        old = _spec(_operation())
        new = _spec(_operation(summary="Updated summary"))
        with tempfile.TemporaryDirectory() as root:
            out = {"openapi": "out/site/openapi.yaml"}

            first = baseline_diff.record(root, out, old, ["one.md"])
            second = baseline_diff.record(root, out, new, ["one.md"])

            self.assertEqual(first["status"], "baseline_created")
            self.assertEqual(second["status"], "compared")
            self.assertEqual(second["summary"]["operations"]["modified"], 1)
            self.assertTrue(os.path.exists(
                os.path.join(root, "out", "site", "changes-report.json")))


if __name__ == "__main__":
    unittest.main()
