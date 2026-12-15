#!/usr/bin/env python3
"""Run me when: you change test-levels.toml or the hosted workflow and must prove that they agree.

Compares the `run:` commands of the hosted workflow with the full level of
`test-levels.toml`. Uses only the standard library.

The Docker image does not copy `test-levels.toml` (see `.dockerignore`), so
the tests skip there. The host gate runs them.
"""
import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DECLARATION = ROOT / "test-levels.toml"
KEYS = {"schema_version", "levels", "escalate", "contract"}
LEVEL_KEYS = {"commands", "timeout_minutes", "exclusive", "ids", "ci_workflow", "ci_only"}
RULE_KEYS = {"reason", "paths", "level", "compare_ids"}
GLOB_CHARS = set("*?[")


def load() -> dict:
    return tomllib.loads(DECLARATION.read_text(encoding="utf-8"))


def workflow_commands(text: str) -> list[str]:
    """The `run:` commands of a workflow, also those of a `run: |` block."""
    found = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        match = re.match(r"^(\s*)(?:- )?run:\s*(.*)$", lines[i])
        i += 1
        if not match:
            continue
        indent, rest = len(match[1]), match[2].strip()
        if rest in ("|", "|-", ">", ">-"):
            while i < len(lines) and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > indent):
                if lines[i].strip():
                    found.append(lines[i].strip())
                i += 1
        elif rest:
            found.append(rest)
    return found


def compare(workflow: list[str], level: list[str], ci_only: list[str]) -> list[str]:
    """Return one finding for each difference.

    Known differences, ignored on purpose:
    - The workflow has two jobs, so it repeats a command (the context check and
      the secret guard). The comparison uses each command one time.
    - The workflow orders its commands by job. The level orders them for one
      sequential run. The comparison ignores the order.
    - A workflow command that starts with a `ci_only` prefix runs only in hosted
      CI. The level does not have it.
    """
    wanted = {cmd for cmd in workflow if not any(cmd.startswith(p) for p in ci_only)}
    declared = set(level)
    findings = [f"missing from the full level: {cmd}" for cmd in sorted(wanted - declared)]
    findings += [f"not in the workflow: {cmd}" for cmd in sorted(declared - wanted)]
    return findings


@unittest.skipUnless(DECLARATION.is_file(), "test-levels.toml is not in this tree (Docker image)")
class DeclarationShape(unittest.TestCase):
    def setUp(self):
        self.data = load()

    def test_keys_that_the_test_uses(self):
        self.assertEqual(self.data["schema_version"], 1)
        self.assertLessEqual(set(self.data), KEYS)
        full = self.data["levels"]["full"]
        self.assertLessEqual(set(full), LEVEL_KEYS)
        self.assertTrue(full["commands"])
        self.assertIs(full["exclusive"], True)
        self.assertEqual(full["ids"], "unittest-verbose")
        self.assertGreaterEqual(full["timeout_minutes"], 30)
        for rule in self.data["escalate"]:
            self.assertLessEqual(set(rule), RULE_KEYS)
            self.assertTrue(rule["reason"])
            self.assertTrue(rule["paths"])

    def test_escalate_file_paths_exist(self):
        for rule in self.data["escalate"]:
            for path in rule["paths"]:
                if GLOB_CHARS & set(path):
                    continue
                self.assertTrue((ROOT / path).is_file(), f"{path} does not exist")

    def test_ci_only_prefixes_match_a_workflow_command_only(self):
        full = self.data["levels"]["full"]
        workflow = workflow_commands((ROOT / full["ci_workflow"]).read_text(encoding="utf-8"))
        for prefix in full.get("ci_only", []):
            self.assertTrue(any(cmd.startswith(prefix) for cmd in workflow), prefix)
            self.assertFalse(any(cmd.startswith(prefix) for cmd in full["commands"]), prefix)


@unittest.skipUnless(DECLARATION.is_file(), "test-levels.toml is not in this tree (Docker image)")
class WorkflowParity(unittest.TestCase):
    def setUp(self):
        self.data = load()
        full = self.data["levels"]["full"]
        self.level = full["commands"]
        self.ci_only = full.get("ci_only", [])
        self.workflow = workflow_commands((ROOT / full["ci_workflow"]).read_text(encoding="utf-8"))

    def test_workflow_matches_the_full_level(self):
        self.assertEqual(compare(self.workflow, self.level, self.ci_only), [])

    def test_a_changed_command_is_found(self):
        changed = [c.replace("--tracked", "--all") for c in self.workflow]
        findings = compare(changed, self.level, self.ci_only)
        self.assertTrue(any(f.startswith("missing") for f in findings))
        self.assertTrue(any(f.startswith("not in the workflow") for f in findings))

    def test_a_new_workflow_command_is_found(self):
        findings = compare(self.workflow + ["python3 scripts/new_check.py"], self.level, self.ci_only)
        self.assertEqual(findings, ["missing from the full level: python3 scripts/new_check.py"])

    def test_a_removed_workflow_command_is_found(self):
        findings = compare([c for c in self.workflow if c != "bash scripts/test_docker.sh"], self.level, self.ci_only)
        self.assertEqual(findings, ["not in the workflow: bash scripts/test_docker.sh"])

    def test_an_empty_ci_only_is_found(self):
        findings = compare(self.workflow, self.level, [])
        self.assertTrue(any("--range" in f for f in findings))


if __name__ == "__main__":
    unittest.main()
