import json
import os
import subprocess
import sys
import tempfile
import unittest

import yaml

from harvester import pipeline, spec_import


def _html(path):
    return f"""
    <html><body><main>
      <h1>Ping</h1>
      <p>请求地址 {path} 请求方式 GET</p>
      <h2>响应参数</h2>
      <table>
        <tr><th>字段</th><th>类型</th><th>描述</th></tr>
        <tr><td>code</td><td>Integer</td><td>status code</td></tr>
      </table>
    </main></body></html>
    """


class BaselineIntegrationTests(unittest.TestCase):
    def _page_config(self, root):
        os.makedirs(os.path.join(root, "config"))
        os.makedirs(os.path.join(root, "html"))
        path = os.path.join(root, "config", "site.yaml")
        cfg = {
            "site": "baseline-smoke",
            "acquire": {
                "order": ["static_html"],
                "static_html": {"enabled": True, "html_root": "html"},
            },
            "selectors": {"body": "main", "title": "h1"},
            "structure": {
                "path_regex": r"请求地址\s+(\S+)",
                "method_regex": r"请求方式\s+(GET|POST)",
                "request_section": ["请求参数"],
                "response_section": ["响应参数"],
                "columns": {"name": 0, "type": 1, "desc": 2},
            },
            "pages": [{"id": "ping", "title": "Ping", "file": "ping.html"}],
            "openapi": {"title": "Baseline API"},
            "output": {
                "markdown_dir": "out/baseline-smoke/markdown",
                "openapi": "out/baseline-smoke/openapi.yaml",
                "models_json": "out/baseline-smoke/models.json",
                "report": "out/baseline-smoke/checks-report.json",
            },
        }
        with open(path, "w", encoding="utf-8") as f:
            yaml.safe_dump(cfg, f, allow_unicode=True)
        return path

    def test_pipeline_update_creates_and_compares_baseline(self):
        with tempfile.TemporaryDirectory() as root:
            config_path = self._page_config(root)
            html_path = os.path.join(root, "html", "ping.html")
            with open(html_path, "w", encoding="utf-8") as f:
                f.write(_html("/v1/ping"))

            first = pipeline.run(config_path, update=True)
            with open(html_path, "w", encoding="utf-8") as f:
                f.write(_html("/v2/ping"))

            second = pipeline.run(config_path, update=True)
            with open(os.path.join(root, "out", "baseline-smoke", "changes-report.json"),
                      encoding="utf-8") as f:
                changes = json.load(f)

            self.assertEqual(first["changes"]["status"], "baseline_created")
            self.assertEqual(second["changes"]["status"], "compared")
            self.assertEqual(changes["summary"]["operations"]["added"], 1)
            self.assertEqual(changes["summary"]["operations"]["removed"], 1)

            with open(os.path.join(root, "out", "baseline-smoke", ".baseline",
                                   "snapshot.json"), "rb") as f:
                baseline_before_failure = f.read()
            os.remove(html_path)
            failed = pipeline.run(config_path, update=True)
            with open(os.path.join(root, "out", "baseline-smoke", ".baseline",
                                   "snapshot.json"), "rb") as f:
                baseline_after_failure = f.read()
            self.assertFalse(failed["ok"])
            self.assertEqual(failed["changes"]["status"], "skipped")
            self.assertEqual(baseline_before_failure, baseline_after_failure)

    def test_spec_import_update_creates_and_compares_baseline(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "config"))
            source_path = os.path.join(root, "source.yaml")
            config_path = os.path.join(root, "config", "site.yaml")
            cfg = {
                "site": "spec-baseline",
                "spec_source": {"file": "source.yaml"},
                "output": {
                    "openapi": "out/spec-baseline/openapi.yaml",
                    "report": "out/spec-baseline/checks-report.json",
                },
            }
            with open(config_path, "w", encoding="utf-8") as f:
                yaml.safe_dump(cfg, f)
            old_spec = {
                "openapi": "3.1.0",
                "info": {"title": "Spec API", "version": "1"},
                "paths": {"/ping": {"get": {
                    "responses": {"200": {"description": "ok"}},
                }}},
            }
            with open(source_path, "w", encoding="utf-8") as f:
                yaml.safe_dump(old_spec, f)
            first = spec_import.run(config_path, update=True)

            new_spec = dict(old_spec)
            new_spec["paths"] = dict(old_spec["paths"])
            new_spec["paths"]["/ping"] = {"get": {
                "summary": "Health check",
                "responses": {"200": {"description": "ok"}},
            }}
            with open(source_path, "w", encoding="utf-8") as f:
                yaml.safe_dump(new_spec, f)
            second = spec_import.run(config_path, update=True)

            self.assertEqual(first["changes"]["status"], "baseline_created")
            self.assertEqual(second["changes"]["status"], "compared")
            self.assertEqual(second["changes"]["summary"]["operations"]["modified"], 1)

    def test_cli_update_prints_change_summary(self):
        with tempfile.TemporaryDirectory() as root:
            config_path = self._page_config(root)
            with open(os.path.join(root, "html", "ping.html"), "w",
                      encoding="utf-8") as f:
                f.write(_html("/v1/ping"))
            repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

            result = subprocess.run(
                [sys.executable, os.path.join(repo, "run.py"), config_path, "--update"],
                cwd=repo,
                check=True,
                capture_output=True,
                text=True,
            )

            self.assertIn("CHANGES:", result.stdout)
            self.assertIn("baseline_created", result.stdout)


if __name__ == "__main__":
    unittest.main()
