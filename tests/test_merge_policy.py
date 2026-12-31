"""Public dependency merge ownership and eligibility contract."""
import copy
import json
import re
from pathlib import Path
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]

class MergePolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = json.loads((ROOT / "renovate.json").read_text())
        self.mergify = yaml.safe_load((ROOT / ".mergify.yml").read_text())

    def test_native_merge_keeps_checks_and_safe_default(self):
        for key, value in {"automerge": False, "automergeType": "pr", "platformAutomerge": True, "automergeStrategy": "squash", "ignoreTests": False}.items():
            self.assertEqual(self.policy.get(key), value, key)
        self.assertIn("config:best-practices", self.policy["extends"])

    def test_only_stable_low_risk_update_classes_are_automatic(self):
        rules = self.policy["packageRules"]
        automatic_types = {kind for rule in rules if rule.get("automerge") is True for kind in rule.get("matchUpdateTypes", [])}
        self.assertEqual(automatic_types, {"minor", "patch", "pin", "pinDigest", "digest", "lockFileMaintenance"})
        for rule in (rule for rule in rules if rule.get("automerge") is True):
            self.assertTrue(rule.get("matchUpdateTypes"))
            self.assertNotIn("major", rule["matchUpdateTypes"])
            if set(rule["matchUpdateTypes"]) & {"minor", "patch"}:
                self.assertEqual(rule.get("matchCurrentVersion"), "!/^0/")
        self.assertTrue(any(r.get("matchCurrentVersion") == "/^0/" and r.get("automerge") is False for r in rules))
        self.assertTrue(any(r.get("matchUpdateTypes") == ["major"] and r.get("automerge") is False for r in rules))
        # Security PRs skip the release-age hold, so they must never merge themselves.
        self.assertIs(self.policy["vulnerabilityAlerts"].get("automerge"), False)

    def test_npm_release_age_is_timestamp_required_and_fail_closed(self):
        rules = self.policy["packageRules"]
        cooldown = next(r for r in rules if r.get("matchDatasources") == ["npm"])
        self.assertEqual(cooldown["minimumReleaseAge"], "14 days")
        self.assertEqual(cooldown["minimumReleaseAgeBehaviour"], "timestamp-required")
        self.assertEqual(cooldown["internalChecksFilter"], "strict")
        self.assertIn("security:minimumReleaseAgePypi", self.policy["extends"])

    def test_high_risk_rules_take_precedence_over_general_automerge(self):
        rules = self.policy["packageRules"]
        last_automatic = max(i for i, rule in enumerate(rules) if rule.get("automerge") is True)
        cooldown = next(i for i, rule in enumerate(rules) if rule.get("minimumReleaseAge") == "14 days")
        self.assertGreater(cooldown, last_automatic)

        def reviewed_rule(predicate, matchers):
            matching = [(i, rule) for i, rule in enumerate(rules) if predicate(rule)]
            self.assertTrue(matching, "Required high-risk rule is missing")
            index, rule = matching[-1]
            self.assertGreater(index, last_automatic)
            if "minimumReleaseAge" in rule and rule["minimumReleaseAge"] is None:
                self.assertGreater(
                    index, cooldown, "Age-clearing review rules must follow cooldown")
            self.assertEqual(
                {key for key in rule if key.startswith(("match", "exclude"))}, matchers,
                "High-risk rule matchers must not narrow its intended scope")
            self.assertFalse(
                any(value.startswith("!") for key in matchers for value in rule[key]),
                "High-risk review scope must not exclude dependencies")
            self.assertIs(rule["automerge"], False)
            self.assertIs(rule["dependencyDashboardApproval"], True)
            return rule

        reviewed_rule(lambda rule: rule.get("matchUpdateTypes") == ["major"],
                      {"matchUpdateTypes"})

        npm_unaged = reviewed_rule(lambda rule:
            rule.get("matchDatasources") == ["npm"] and
            set(rule.get("matchUpdateTypes", [])) == {"pin", "pinDigest", "digest", "lockFileMaintenance"},
            {"matchDatasources", "matchUpdateTypes"})
        self.assertIsNone(npm_unaged["minimumReleaseAge"])

        managers = {"github-actions", "terraform", "circleci", "dockerfile",
                    "docker-compose", "custom.regex"}
        reviewed_rule(lambda rule: managers.issubset(rule.get("matchManagers", [])),
                      {"matchManagers"})
        paths = {"infra/**", ".github/workflows/**", ".circleci/**"}
        reviewed_rule(lambda rule: paths.issubset(rule.get("matchFileNames", [])),
                      {"matchFileNames"})
        reviewed_rule(lambda rule:
            rule.get("matchDatasources") == ["node-version", "python-version"] and
            "matchUpdateTypes" not in rule, {"matchDatasources"})
        packages = {"@modelcontextprotocol/**", "@cloudflare/**", "wrangler",
                    "miniflare", "@google-cloud/**", "@azure/**", "jose",
                    "cryptography", "google-auth", "mcp"}
        reviewed_rule(lambda rule: packages.issubset(rule.get("matchPackageNames", [])),
                      {"matchPackageNames"})

        maintenance = reviewed_rule(
            lambda rule: rule.get("matchUpdateTypes") == ["lockFileMaintenance"],
            {"matchUpdateTypes"})
        self.assertIsNone(maintenance["minimumReleaseAge"])
        unaged = reviewed_rule(lambda rule:
            set(rule.get("matchUpdateTypes", [])) == {"lockfileUpdate", "rollback", "bump", "replacement"},
            {"matchUpdateTypes"})
        self.assertIsNone(unaged["minimumReleaseAge"])
        security_patch = reviewed_rule(lambda rule:
            rule.get("matchDatasources") == ["node-version", "python-version"] and
            rule.get("matchUpdateTypes") == ["patch"],
            {"matchDatasources", "matchUpdateTypes"})
        self.assertEqual(security_patch["schedule"], [])
        self.assertIn("security-toolchain", security_patch["addLabels"])

        # This is an update-discovery exclusion, not another merge-policy rule.
        compatibility = next(rule for rule in rules if
            rule.get("matchDatasources") == ["python-version"] and
            rule.get("matchFileNames") == [".github/workflows/ci.yml"])
        self.assertIs(compatibility["enabled"], False)
        self.assertEqual(compatibility["matchManagers"], ["github-actions"])
        self.assertEqual(compatibility["matchDatasources"], ["python-version"])
        self.assertEqual(compatibility["matchFileNames"], [".github/workflows/ci.yml"])
        pattern = compatibility["matchCurrentValue"]
        self.assertTrue(pattern.startswith("/") and pattern.endswith("/"))
        for manager, datasource, filename, version, expected in [
            ("github-actions", "python-version", ".github/workflows/ci.yml", "3.12", True),
            ("github-actions", "python-version", ".github/workflows/ci.yml", "3.13", True),
            ("github-actions", "python-version", ".github/workflows/ci.yml", "3.14", False),
            ("github-actions", "python-version", ".github/workflows/ci.yml", "3.12.1", False),
            ("custom.regex", "python-version", ".github/workflows/ci.yml", "3.12", False),
            ("github-actions", "github-tags", ".github/workflows/ci.yml", "3.12", False),
            ("github-actions", "python-version", ".github/workflows/other.yml", "3.13", False),
        ]:
            with self.subTest(manager=manager, datasource=datasource, filename=filename, version=version):
                matches = (manager in compatibility["matchManagers"] and
                           datasource in compatibility["matchDatasources"] and
                           filename in compatibility["matchFileNames"] and
                           re.search(pattern[1:-1], version) is not None)
                self.assertEqual(matches, expected)
        self.assertEqual(self.policy["vulnerabilityAlerts"]["schedule"], [])
        self.assertEqual(self.policy["vulnerabilityAlerts"]["prCreation"], "immediate")
        self.assertTrue(self.policy["platformAutomerge"])
        self.assertFalse(self.policy["ignoreTests"])

    def test_narrowed_high_risk_review_rules_are_rejected(self):
        for index, rule in enumerate(self.policy["packageRules"]):
            if (rule.get("automerge") is not False or
                    rule.get("dependencyDashboardApproval") is not True):
                continue
            mutations = [
                ("matchBaseBranches", ["main"]),
                ("matchUpdateTypes", ["patch"]),
                ("excludePackageNames", ["jose"]),
            ]
            for matcher in ("matchPackageNames", "matchManagers", "matchFileNames"):
                if matcher in rule:
                    mutations.append((matcher, [*rule[matcher], "!" + rule[matcher][0]]))
            for matcher, value in mutations:
                if rule.get(matcher) == value:
                    continue
                with self.subTest(rule=rule["description"], matcher=matcher):
                    check = MergePolicyTests(
                        "test_high_risk_rules_take_precedence_over_general_automerge")
                    check.policy = copy.deepcopy(self.policy)
                    check.policy["packageRules"][index][matcher] = value
                    with self.assertRaises(AssertionError):
                        check.test_high_risk_rules_take_precedence_over_general_automerge()

    def test_age_clearing_rules_cannot_precede_npm_cooldown(self):
        for index, rule in enumerate(self.policy["packageRules"]):
            if "minimumReleaseAge" not in rule or rule["minimumReleaseAge"] is not None:
                continue
            with self.subTest(rule=rule["description"]):
                check = MergePolicyTests(
                    "test_high_risk_rules_take_precedence_over_general_automerge")
                check.policy = copy.deepcopy(self.policy)
                rules = check.policy["packageRules"]
                moved = rules.pop(index)
                cooldown = next(i for i, candidate in enumerate(rules)
                                if candidate.get("minimumReleaseAge") == "14 days")
                rules.insert(cooldown, moved)
                with self.assertRaisesRegex(
                        AssertionError, "Age-clearing review rules must follow cooldown"):
                    check.test_high_risk_rules_take_precedence_over_general_automerge()

    def test_mergify_does_not_queue_or_housekeep_renovate(self):
        # auto_merge_conditions triggers autoqueue, not just a required check.
        # A required Mergify status can evaluate Renovate without queueing it.
        self.assertIn("-author = renovate[bot]",
                      self.mergify["merge_protections_settings"]["auto_merge_conditions"])
        self.assertNotIn("priority_rules", self.mergify)
        self.assertTrue(self.mergify["queue_rules"])
        for queue in self.mergify["queue_rules"]:
            self.assertIn("-author = renovate[bot]", queue["queue_conditions"])
        for rule in self.mergify["pull_request_rules"]:
            self.assertFalse({"queue", "merge"} & set(rule["actions"]))
            self.assertIn("-author = renovate[bot]", rule["conditions"])

    def test_auto_merge_is_labelled_reviewed_and_same_repository(self):
        auto = self.mergify["merge_protections_settings"]["auto_merge_conditions"]
        self.assertIn("label = merge-ready", auto)
        self.assertIn("author = arbitraged-life", auto)
        [queue] = self.mergify["queue_rules"]
        for condition in ("label = merge-ready", "author = arbitraged-life", "-from-fork"):
            self.assertIn(condition, queue["queue_conditions"])
        # The strict up-to-date ruleset only works with serial in-place checks.
        self.assertEqual(queue["batch_size"], 1)
        self.assertEqual(self.mergify["merge_queue"]["max_parallel_checks"], 1)
        gate = next(r for r in self.mergify["merge_protections"]
                    if r["name"] == "labelled auto-merge review gate")
        self.assertIn("label = merge-ready", gate["if"])
        for condition in ("-draft", "-from-fork", "-label = sdlc:hold",
                          "-label = review-remediation:hold", "-label = do-not-merge",
                          "#review-threads-unresolved = 0",
                          "check-success = @cubic-dev-ai/cubic · AI code reviewer"):
            self.assertIn(condition, gate["success_conditions"])

    def test_ci_changes_need_a_second_label(self):
        gate = next(r for r in self.mergify["merge_protections"]
                    if r["name"] == "CI changes need a second label")
        self.assertEqual(gate["success_conditions"], ["label = ci-change-approved"])
        self.assertIn("-author = renovate[bot]", gate["if"])
        [files] = [c for c in gate["if"] if c.startswith("files ~= ")]
        pattern = re.compile(files.removeprefix("files ~= "))
        for path in (".github/workflows/ci.yml", ".github/actions/x/action.yml", ".mergify.yml",
                     "cubic.yaml", ".cubic.yaml", "scripts/setup", "scripts/validate",
                     "scripts/trufflehog_gate.py", "scripts/pr/lifecycle.py",
                     ".github/actionlint.yaml", ".qlty/qlty.toml", ".pre-commit-config.yaml",
                     "scripts/ci_fixture_compatibility.py", "scripts/requirements-validation.txt",
                     "AGENTS.md", "SECURITY.md", "package.json", "package-lock.json",
                     "scripts/audit_dependencies.py", "scripts/generate_architecture.py", "scripts/skills.py"):
            self.assertIsNotNone(pattern.search(path), path)
        for path in ("docs/merge-automation.md", "scripts/validate-other", "docs/AGENTS.md",
                     ".github/published-release-pins.json", "runtime/router.py"):
            self.assertIsNone(pattern.search(path), path)

    def test_actionlint_compatibility_is_one_exact_runner_label(self):
        config = yaml.safe_load((ROOT / ".github/actionlint.yaml").read_text())
        ignores = config["paths"][".github/workflows/**/*.{yml,yaml}"]["ignore"]
        self.assertEqual(len(ignores), 1)
        regex = ignores[0]
        self.assertIsNotNone(re.search(regex, 'label "ubuntu-26.04" is unknown. available labels are ...'))
        for other in ('label "ubuntu-26.04-arm" is unknown.',
                      'label "ubuntu-26.05" is unknown.',
                      'job has unpinned uses reference',
                      'label "ubuntu-26.04" conflicts with other label'):
            self.assertIsNone(re.search(regex, other))

    def test_existing_required_security_and_ci_results_remain(self):
        gate = next(r for r in self.mergify["merge_protections"] if r["name"] == "main branch validation")
        for condition in ["#changes-requested-reviews-by = 0", "check-success = @github-actions/validate (ubuntu-24.04)", "check-success = @github-actions/validate (macos-15)", "check-success = @github-actions/secrets", "check-success = qlty check", "check-success = @gitguardian/GitGuardian Security Checks", "check-success = @socket-security/Socket Security: Pull Request Alerts"]:
            self.assertIn(condition, gate["success_conditions"])
