"""Report exporters: JSON (default) and JUnit XML.

JUnit XML is the standard test-report interchange format: GitHub Actions
("actions/upload-artifact" + test-report annotations), Jenkins, GitLab
CI, and Azure Pipelines all render it natively.

Zero dependencies: xml.etree from the stdlib.
"""
from __future__ import annotations

import json
from pathlib import Path
from xml.etree import ElementTree as ET


def write_json(report: dict, out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2))
    return out


def _junit_suite(report: dict) -> ET.ElementTree:
    suite = ET.Element("testsuite", {
        "name": f"ai-agent-e2e [{report['mode']}]",
        "tests": str(report["total"]),
        "failures": str(report["failed"]),
        "errors": "0",
        "skipped": str(report.get("skipped", 0)),
        "time": str(round(sum(r["seconds"] for r in report["results"]), 3)),
    })
    # Token usage as suite-level properties (JUnit has no dedicated field):
    # visible in CI test-report renderers and the raw XML.
    tok = report.get("tokens") or {}
    props = ET.SubElement(suite, "properties")
    for field in ("agent", "judge"):
        block = tok.get(field) or {}
        for key in ("prompt", "completion", "total"):
            if int(block.get(key, 0)):
                ET.SubElement(props, "property", {
                    "name": f"tokens.{field}.{key}",
                    "value": str(int(block.get(key, 0))),
                })
    for r in report["results"]:
        case = ET.SubElement(suite, "testcase", {
            "classname": f"ai-agent-e2e.{report['mode']}",
            "name": r["scenario"],
            "time": str(r["seconds"]),
        })
        if r["status"] == "FAIL":
            fail = ET.SubElement(case, "failure", {"message": r["reason"] or ""})
            fail.text = r["reason"] or ""
        elif r["status"] == "SKIP":
            ET.SubElement(case, "skipped", {
                "message": r.get("reason") or "live-only scenario in offline mode"
            })
    return ET.ElementTree(suite)


def write_junit(report: dict, out: Path) -> Path:
    tree = _junit_suite(report)
    out.parent.mkdir(parents=True, exist_ok=True)
    ET.indent(tree, space="  ")  # pretty-print (Python 3.9+)
    tree.write(out, encoding="unicode", xml_declaration=True)
    return out


def write_report(report: dict, out: Path, fmt: str) -> Path:
    """fmt: 'json' or 'junit'. Extension alone also decides:
    --out *.xml or *.junit -> junit."""
    if fmt == "junit" or out.suffix.lower() in (".xml", ".junit"):
        return write_junit(report, out)
    return write_json(report, out)
