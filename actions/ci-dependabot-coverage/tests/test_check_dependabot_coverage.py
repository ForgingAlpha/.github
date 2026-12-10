import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import yaml


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_dependabot_coverage.py"
ROOT = Path(__file__).resolve().parents[3]
ACTION = ROOT / "actions" / "ci-dependabot-coverage" / "action.yml"
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
TEMPLATES = ROOT / "templates" / "dependabot"
SPEC = importlib.util.spec_from_file_location("check_dependabot_coverage", SCRIPT)
checker = importlib.util.module_from_spec(SPEC)
if SPEC.loader is None:
    raise RuntimeError(
        f"WHAT: could not load Dependabot coverage checker from {SCRIPT}. "
        "WHY: these tests import the reusable coverage checker directly. "
        "HOW: restore actions/ci-dependabot-coverage/scripts/check_dependabot_coverage.py."
    )
sys.modules[SPEC.name] = checker
SPEC.loader.exec_module(checker)


class CheckDependabotCoverageTest(unittest.TestCase):
    def setUp(self):
        self.tmp, self.root = self.make_repo()

    def tearDown(self):
        self.tmp.cleanup()

    def make_repo(self):
        tmp = tempfile.TemporaryDirectory()
        root = Path(tmp.name)
        subprocess.run(
            ["git", "init", "-b", "main"],
            cwd=root,
            check=True,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for key, value in (
            ("user.email", "test@example.invalid"),
            ("user.name", "Test"),
        ):
            subprocess.run(
                ["git", "config", key, value],
                cwd=root,
                check=True,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        return tmp, root

    def run_git(self, *args):
        return subprocess.run(
            ["git", *args],
            cwd=self.root,
            check=True,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def write_text(self, relative_path, content):
        path = self.root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        self.run_git("add", relative_path)
        return path

    def write_dependabot(self, updates, extra_comments=""):
        path = self.root / ".github" / "dependabot.yml"
        path.parent.mkdir(parents=True, exist_ok=True)
        text = extra_comments
        text += yaml.safe_dump({"version": 2, "updates": updates}, sort_keys=False)
        path.write_text(text, encoding="utf-8")
        self.run_git("add", ".github/dependabot.yml")
        return path

    def validate(self):
        return checker.validate(self.root, self.root / ".github" / "dependabot.yml", "dev")

    def write_weekly_wrapper(self):
        self.write_text("renovate.json", '{"extends":["local>ForgingAlpha/.github:renovate-weekly"]}')

    def test_weekly_inventory_reports_each_uncovered_surface(self):
        self.write_weekly_wrapper()
        self.write_dependabot([{"package-ecosystem": "npm", "directory": "/other", "open-pull-requests-limit": 0}])
        fixtures = [
            (".github/workflows/ci.yml", "name: CI\n", "github-actions"),
            ("actions/example/action.yml", "name: Example\nruns:\n  using: composite\n  steps: []\n", "github-actions"),
            ("Cargo.toml", "[package]\nname = \"app\"\nversion = \"0.1.0\"\n", "cargo"),
            ("package.json", "{\"private\": true}\n", "npm"),
            ("mix.exs", "defmodule Example.MixProject do\nend\n", "mix"),
            ("requirements.txt", "requests==2.0.0\n", "pip"),
        ]

        for relative_path, content, _ in fixtures:
            self.write_text(relative_path, content)
        errors = self.validate()
        for relative_path, _, ecosystem in fixtures:
            with self.subTest(relative_path=relative_path):
                self.assertTrue(any(f"{relative_path}: missing Dependabot coverage for {ecosystem}" in error
                                    for error in errors), errors)

    def test_only_valid_dev_wrappers_cover_surfaces_without_dependabot(self):
        good = "local>ForgingAlpha/.github:renovate-dev"
        self.write_text("tests/browser/package.json", "{}")
        for options in ({}, {"$schema": "url"}, {"forkProcessing": "enabled"}):
            self.write_text("renovate.json", json.dumps({"extends": [good], **options}))
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(checker.main(["--root", str(self.root), "--default-branch", "dev"]), 0)
            self.assertEqual(output.getvalue().splitlines()[0], f"Renovate covers all detected dependency surfaces through {good}.")
        for branch_args in ([], ["--default-branch", "main"]):
            with self.subTest(branch_args=branch_args), redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(checker.main(["--root", str(self.root), *branch_args]), 1)
                self.assertIn("requires dev as the repository default branch", errors.getvalue())
        for raw in ("{", "[]", "{}", json.dumps({"extends": good}), json.dumps({"extends": [good, good]}),
                    json.dumps({"extends": ["local>Other/.github:renovate-dev"]})):
            self.write_text("renovate.json", raw)
            self.assertTrue(self.validate())
        for options in ({"enabled": False}, {"enabled": False, "ignorePaths": ["**"], "automerge": True},
                        {"packageRules": []}, {"enabled": True}, {"dependencyDashboardApproval": True},
                        {"dependencyDashboardApproval": 1}):
            with self.subTest(options=options):
                self.write_text("renovate.json", json.dumps({"extends": [good], **options}))
                self.assertTrue(self.validate())

    def test_renovate_only_rejects_competing_config_sources(self):
        self.write_text("renovate.json", '{"extends":["local>ForgingAlpha/.github:renovate-dev"]}')
        for path, content, diagnostic in ((".github/renovate.json5", "{}", "alternate Renovate"),
                                          ("package.json", '{"renovate":{}}', "package.json renovate")):
            with self.subTest(path=path):
                extra = self.write_text(path, content)
                errors = self.validate()
                extra.unlink()
                self.assertIn(diagnostic, " ".join(errors))

    def test_dev_rejects_tracked_surfaces_under_its_ignored_directories(self):
        self.write_text("renovate.json", json.dumps({"extends": [checker.DEV_PRESET]}))
        action = "runs:\n  using: composite\n  steps:\n    - uses: actions/checkout@" + "a" * 40 + " # v4\n"
        paths = {
            "actions/examples/deploy/action.yml": action,
            "vendor/deploy/action.yaml": action,
            "examples/demo/package.json": "{}",
            "apps/node_modules/pkg/package.json": "{}",
            "bower_components/pkg/Cargo.toml": "[package]\n",
            "vendor/ci-requirements.dev.pip": "idna==3.6\n",
            "examples/requirements_test.txt": "idna==3.6\n",
        }
        for path, content in paths.items():
            self.write_text(path, content)
        self.write_text(".github/workflows/release.yml",
                        "jobs:\n  deploy:\n    steps:\n      - uses: ./actions/examples/deploy\n")

        errors = self.validate()
        self.assertEqual(len(errors), len(paths), errors)
        self.write_dependabot([{"package-ecosystem": "npm", "directory": "/", "open-pull-requests-limit": 0}])
        self.assertEqual(self.validate(), errors)
        for path in paths:
            with self.subTest(path=path):
                error = next(error for error in errors if path in error)
                for message in ("WHAT:", "WHY:", "ignorePaths", "HOW:"):
                    self.assertIn(message, error)

    def test_dev_rejects_vendored_pip_requirements_and_accepts_the_same_pins_outside_vendor(self):
        self.write_text("renovate.json", json.dumps({"extends": [checker.DEV_PRESET]}))
        self.write_text("requirements.txt", "-r vendor/requirements-prod.txt\n")
        self.write_text("vendor/requirements-prod.txt", "idna==3.6\n")

        diagnostics = "\n".join(self.validate())
        self.assertIn("vendor/requirements-prod.txt: WHAT: tracked pip requirements file", diagnostics)
        self.assertIn("requirements.txt: WHAT: pip includes vendor/requirements-prod.txt", diagnostics)

        self.run_git("mv", "vendor", "deps")
        self.write_text("requirements.txt", "-r deps/requirements-prod.txt\n")
        self.assertEqual(self.validate(), [])

    def test_dev_checks_ignored_targets_of_nested_pip_includes_regardless_of_filename(self):
        self.write_text("renovate.json", json.dumps({"extends": [checker.DEV_PRESET]}))
        self.write_text("app/test-requirements.pip", "--requirement=config/base.in\n")
        targets = ("vendor/pinned versions.in", "examples/extra.lock", "vendor/local pins.txt")
        for path in targets:
            self.write_text(path, "idna==3.6\n")
        self.write_text(
            "app/config/base.in",
            '-c "../../vendor/pinned versions.in"  # production constraints\n'
            "-r../../examples/\\\nextra.lock\n"
            f"--constraint={(self.root / 'vendor/local pins.txt').as_uri()}\n",
        )

        errors = self.validate()
        self.assertEqual(len(errors), 1 + len(targets), errors)
        self.assertIn("app/test-requirements.pip: WHAT: pip includes app/config/base.in, which Renovate", "\n".join(errors))
        for path in targets:
            self.assertIn(f"app/config/base.in: WHAT: pip includes {path} under a renovate-dev ignorePaths directory",
                          "\n".join(errors))

        self.write_text("renovate.json", '{"extends":["local>ForgingAlpha/.github:renovate-weekly"]}')
        self.write_dependabot([])
        self.assertEqual(self.validate(), [])

    def test_dev_reports_only_the_local_include_among_comments_urls_and_similarly_named_pip_files(self):
        self.write_text("renovate.json", json.dumps({"extends": [checker.DEV_PRESET]}))
        self.write_text("app/requirements.prod.txt", "# -r ../vendor/pins.in\n"
                        "--constraint https://example.org/vendor/pins.in\n"
                        "-r ../vendor/../vendor-tools/constraints.in\n")
        self.write_text("vendor-tools/constraints.in", "idna==3.6\n")
        self.write_text("vendor/requirements-prod-linux.txt", "idna==3.6\n")
        errors = self.validate()
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("app/requirements.prod.txt: WHAT: pip includes vendor-tools/constraints.in, which Renovate", errors[0])

    def test_dev_rejects_unmatched_pip_includes_and_accepts_a_renamed_requirements_file(self):
        self.write_text("renovate.json", json.dumps({"extends": [checker.DEV_PRESET]}))
        for target in ("deps/runtime.txt", "constraints.txt"):
            with self.subTest(target=target):
                self.write_text("requirements.txt", f"-r {target}\n")
                self.write_text(target, "idna==3.6\n")
                errors = self.validate()
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(f"requirements.txt: WHAT: pip includes {target}", errors[0])
                self.assertIn("pip_requirements", errors[0])

        self.run_git("mv", "deps/runtime.txt", "deps/requirements-prod.txt")
        self.write_text("requirements.txt", "-r deps/requirements-prod.txt\n")
        self.assertEqual(self.validate(), [])

    def test_dev_checks_each_action_pin_and_reports_its_source_line(self):
        self.write_text("renovate.json", json.dumps({"extends": [checker.DEV_PRESET]}))
        ref = "org/build/.github/workflows/build.yml@" + "b" * 40
        self.write_text(".github/workflows/a.yml", f'jobs:\n  build:\n    uses: "{ref}"\n')
        self.write_text(".github/workflows/z.yml", f"jobs:\n  build:\n    uses: {ref} # v2\n")
        action_ref = "org/action@" + "a" * 40
        self.write_text("tools/build/action.yaml",
                        f"runs:\n  using: composite\n  steps:\n    - uses: '{action_ref}' # pinned for CI\n")

        errors = self.validate()
        self.assertEqual(len(errors), 2, errors)
        for location in (".github/workflows/a.yml:3", "tools/build/action.yaml:4"):
            with self.subTest(location=location):
                error = next(error for error in errors if location in error)
                for message in ("WHAT:", "WHY:", "unversioned-reference", "HOW:"):
                    self.assertIn(message, error)

        self.write_text("renovate.json", '{"extends":["local>ForgingAlpha/.github:renovate-config"]}')
        self.write_dependabot([{"package-ecosystem": "github-actions", "directory": "/"}])
        self.assertEqual(self.validate(), [])

    def test_dev_accepts_tracked_action_pins_with_version_or_branch_comments(self):
        self.write_text("renovate.json", json.dumps({"extends": [checker.DEV_PRESET]}))
        ref = "actions/checkout@" + "a" * 40
        self.write_text(".github/workflows/ci.yml", f"""jobs:
  check:
    steps:
      - uses: "{ref}" # v4.1.1
      - uses: ./tools/build
      - uses: ForgingAlpha/.github/actions/ci-rust@main
      - run: |
          # Example consumed by a shell script
          uses: {ref}
""")
        self.write_text("tools/build/action.yaml", f"runs:\n  using: composite\n  steps:\n    - uses: {ref} # stable\n")
        self.write_text("examples-guide/package.json", "{}")
        ignored = self.root / "examples" / "package.json"
        ignored.parent.mkdir()
        ignored.write_text("{}", encoding="utf-8")
        self.assertEqual(self.validate(), [])

    def test_root_preset_is_required_with_and_without_detected_surfaces(self):
        self.write_text("README.md", "# Example\n")
        self.assertIn("root renovate.json is required", self.validate()[0])
        self.write_text("package.json", "{}")
        self.write_dependabot([{"package-ecosystem": "npm", "directory": "/", "open-pull-requests-limit": 0}])
        self.assertIn("root renovate.json is required", self.validate()[0])
        self.write_text("renovate.json", '{"forkProcessing":"enabled"}')
        self.assertIn("must extend only one", self.validate()[0])

    def test_legacy_presets_require_inventory_even_without_detected_surfaces(self):
        for name in ("renovate-config", "renovate-weekly"):
            with self.subTest(name=name):
                wrapper = {"extends": ["local>ForgingAlpha/.github:" + name]}
                self.write_text("renovate.json", json.dumps(wrapper))
                self.assertIn("requires a Dependabot", " ".join(self.validate()))
                self.write_text("renovate.json", json.dumps(dict(wrapper, enabled=False)))
                self.assertIn("forbidden policy overrides", " ".join(self.validate()))

    def test_alternate_config_cannot_replace_a_root_wrapper(self):
        self.write_text(".github/renovate.json5", '{"enabled": false}')
        self.assertIn("alternate Renovate config", " ".join(self.validate()))

    def test_unsafe_or_ambiguous_inventory_fails_even_without_surfaces(self):
        path = self.write_text(".github/dependabot.yaml", "version: 2\nupdates: []\n")
        other = path.with_suffix(".yml")
        other.symlink_to(path.name)
        self.assertIn("must be a regular file", " ".join(self.validate()))
        other.unlink()
        other.touch()
        self.assertIn("ambiguous Dependabot configuration", " ".join(self.validate()))

    def test_github_must_be_a_regular_directory(self):
        self.write_text("renovate.json", '{"extends":["local>ForgingAlpha/.github:renovate-dev"]}')
        directory = self.root / ".github"
        for kind in ("dangling symlink", "directory symlink", "file"):
            with self.subTest(kind=kind):
                directory.unlink(missing_ok=True)
                if kind == "file":
                    directory.touch()
                else:
                    directory.symlink_to(self.root if kind == "directory symlink" else self.root / "missing")
                self.assertEqual(self.validate(), [".github must be a regular directory"])

    def test_unreadable_inventory_reports_the_path(self):
        path = self.root / ".github/dependabot.yaml"
        errors = []
        self.assertEqual(checker.read_yaml_mapping(path, errors), {})
        self.assertIn(str(path), errors[0])
        self.assertIn("could not read Dependabot configuration", errors[0])

    def test_dev_permits_security_only_inventory_for_private_registries(self):
        self.write_text("renovate.json", json.dumps({"extends": [checker.DEV_PRESET]}))
        self.write_text("package.json", "{}")
        registry = {"type": "npm-registry", "url": "https://packages.example.invalid", "token": "${{secrets.NPM_TOKEN}}"}
        block = {"package-ecosystem": "npm", "directory": "/", "schedule": {"interval": "weekly"},
                 "registries": ["private"], "open-pull-requests-limit": 0}
        config = {"version": 2, "registries": {"private": registry}, "updates": [block]}
        for suffix in ("yml", "yaml"):
            path = self.write_text(".github/dependabot." + suffix, yaml.safe_dump(config))
            self.assertEqual(self.validate(), [])
            for overrides, error in (({"open-pull-requests-limit": 1}, "open-pull-requests-limit: 0"),
                                     ({"target-branch": "dev"}, "must omit target-branch")):
                path.write_text(yaml.safe_dump(dict(config, updates=[block | overrides])))
                self.assertIn(error, self.validate()[0])
            path.unlink()

    def test_both_dependabot_spellings_check_weekly_coverage(self):
        self.write_weekly_wrapper()
        self.write_text("package.json", "{}")
        for suffix in ("yml", "yaml"):
            path = self.write_text(".github/dependabot." + suffix, "version: 2\nupdates: []\n")
            self.assertIn("missing Dependabot coverage for npm", self.validate()[0])
            path.write_text("version: 2\nupdates: [{package-ecosystem: npm, directory: /}]\n")
            self.assertEqual(self.validate(), [])
            path.unlink()

    def test_nested_action_manifest_requires_matching_github_actions_directory(self):
        self.write_weekly_wrapper()
        self.write_text(".github/workflows/ci.yml", "name: CI\n")
        self.write_text("actions/example/action.yml", "name: Example\nruns:\n  using: composite\n  steps: []\n")
        self.write_dependabot(
            [
                {
                    "package-ecosystem": "github-actions",
                    "directory": "/",
                    "schedule": {"interval": "weekly"},
                }
            ]
        )

        errors = self.validate()

        self.assertTrue(
            any("/actions/example" in error for error in errors),
            "Dependabot coverage must require nested action manifest directories. "
            "WHY: composite action dependencies are updateable surfaces separate from workflows. "
            f"HOW: add /actions/* coverage; errors={errors!r}",
        )

        self.write_dependabot(
            [
                {
                    "package-ecosystem": "github-actions",
                    "directories": ["/", "/actions/*"],
                    "schedule": {"interval": "weekly"},
                }
            ]
        )

        self.assertEqual(
            self.validate(),
            [],
            "Dependabot coverage must accept directories entries that cover workflows and nested actions. "
            "WHY: shared repos use one github-actions update block with directories. "
            "HOW: inspect directory glob matching.",
        )

    def test_unmanaged_surfaces_require_documented_reason(self):
        self.write_weekly_wrapper()
        self.write_text("requirements.txt", "requests==2.0.0\n")
        self.write_dependabot(
            [],
            extra_comments="# alphaapps-dependabot-unmanaged: pip /\n",
        )

        errors = self.validate()

        self.assertTrue(
            any("malformed unmanaged" in error for error in errors),
            "Dependabot coverage must reject unmanaged comments without a reason. "
            "WHY: intentionally unmanaged dependency surfaces need explicit review evidence. "
            f"HOW: add ' - <reason>' to the comment; errors={errors!r}",
        )

        self.write_dependabot(
            [],
            extra_comments="# alphaapps-dependabot-unmanaged: pip / -    \n",
        )

        errors = self.validate()

        self.assertTrue(
            any("has no reason" in error for error in errors),
            "Dependabot coverage must reject whitespace-only unmanaged reasons. "
            "WHY: exceptions need actual review evidence, not blank text after a dash. "
            f"HOW: inspect unmanaged reason trimming; errors={errors!r}",
        )

        self.write_dependabot(
            [],
            extra_comments="# alphaapps-dependabot-unmanaged: pip / - vendored runtime image owns Python updates\n",
        )

        self.assertEqual(
            self.validate(),
            [],
            "Dependabot coverage must accept an unmanaged surface only with a documented reason. "
            "WHY: exceptions are allowed only when review evidence is explicit. "
            "HOW: inspect unmanaged comment parsing.",
        )

    def test_directories_globs_cover_multiple_manifest_directories(self):
        self.write_weekly_wrapper()
        self.write_text("apps/web/package.json", "{\"private\": true}\n")
        self.write_text("apps/admin/package.json", "{\"private\": true}\n")
        self.write_dependabot(
            [
                {
                    "package-ecosystem": "npm",
                    "directories": ["/apps/*"],
                    "schedule": {"interval": "weekly"},
                }
            ]
        )

        self.assertEqual(
            self.validate(),
            [],
            "Dependabot coverage must support directories globs for repeated manifest directories. "
            "WHY: mixed app repos should avoid duplicate update blocks for the same ecosystem. "
            "HOW: inspect directory glob matching.",
        )

    def test_report_mode_prints_findings_without_failure(self):
        self.write_weekly_wrapper()
        self.write_dependabot([{"package-ecosystem": "npm", "directory": "/other", "open-pull-requests-limit": 0}])
        self.write_text("package.json", "{\"private\": true}\n")
        stderr = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
            result = checker.main(["--root", str(self.root), "--mode", "report"])

        self.assertEqual(
            result,
            0,
            "Dependabot coverage report mode must exit successfully with findings. "
            "WHY: some repos may stage coverage rollout as a report before failing. "
            f"HOW: inspect mode handling; stderr={stderr.getvalue()!r}",
        )
        self.assertIn(
            "missing Dependabot coverage",
            stderr.getvalue(),
            "Dependabot coverage report mode must still print actionable findings. "
            f"WHY: report mode should not hide missing coverage. stderr={stderr.getvalue()!r}",
        )

    def test_filesystem_fallback_prunes_generated_directories(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "node_modules" / "pkg").mkdir(parents=True)
        (root / "node_modules" / "pkg" / "package.json").write_text(
            "{\"private\": true}\n",
            encoding="utf-8",
        )
        (root / "package.json").write_text("{\"private\": true}\n", encoding="utf-8")

        files = checker.tracked_files(root)

        self.assertEqual(
            files,
            ["package.json"],
            "Dependabot coverage fallback discovery must prune generated dependency directories. "
            "WHY: validation latency should not scale with node_modules or other build output. "
            f"HOW: inspect os.walk directory pruning; files={files!r}",
        )

    def test_action_validates_inputs_before_python_checker(self):
        action = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
        run_blocks = "\n".join(
            step.get("run", "")
            for step in action["runs"]["steps"]
            if isinstance(step, dict)
        )

        for expected in (
            "Invalid mode input",
            "Invalid config-path input",
            ".github/dependabot.yml|.github/dependabot.yaml",
            "not an arbitrary file",
            "scripts/check_dependabot_coverage.py",
        ):
            with self.subTest(expected=expected):
                self.assertIn(
                    expected,
                    run_blocks,
                    "ci-dependabot-coverage must fail closed before invoking the checker with bad inputs. "
                    "WHY: shared action diagnostics should be WHAT/WHY/HOW and consistent with other composites. "
                    f"HOW: restore shell input validation in {ACTION}.",
                )

    def test_action_runs_the_checker_in_isolated_python(self):
        self.write_text("package.json", "{}")
        self.write_text("renovate.json", '{"extends":["local>ForgingAlpha/.github:renovate-dev"]}')
        steps = yaml.safe_load(ACTION.read_text())["runs"]["steps"]
        check = next(step for step in steps if step["name"] == "Validate Dependabot coverage")
        self.assertEqual(check["env"]["DEFAULT_BRANCH"], "${{ inputs.default-branch }}")
        env = dict(os.environ, PYTHONHOME=str(self.root), GITHUB_ACTION_PATH=str(ACTION.parent),
                   DEFAULT_BRANCH="dev", DEPENDABOT_CONFIG_PATH=".github/dependabot.yml", DEPENDABOT_COVERAGE_MODE="fail")
        result = subprocess.run(["bash", "-c", check["run"]], cwd=self.root, env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"Renovate covers all detected dependency surfaces through {checker.DEV_PRESET}", result.stdout)

    def test_parent_ci_dogfoods_dependabot_coverage_action(self):
        workflow_text = WORKFLOW.read_text(encoding="utf-8")
        workflow = yaml.safe_load(workflow_text)
        caller = next(step for job in workflow["jobs"].values() for step in job.get("steps", [])
                      if step.get("uses") == "./actions/ci-dependabot-coverage")
        expression = "${{ github.event.repository.default_branch }}"
        action_default = yaml.safe_load(ACTION.read_text())["inputs"]["default-branch"]["default"]
        self.assertEqual(action_default, expression)
        self.assertIn(caller.get("with", {}).get("default-branch", expression), (expression,))
        self.assertIn(
            "uses: ./actions/ci-dependabot-coverage",
            workflow_text,
            "Parent CI must dogfood ci-dependabot-coverage before relying on unit tests. "
            "WHY: shared composite actions should validate their in-branch action.yml wiring in CI. "
            f"HOW: add a local uses step to {WORKFLOW}.",
        )

    def test_dependabot_templates_are_v2_configs_with_github_actions_coverage(self):
        template_paths = sorted(TEMPLATES.glob("*.yml"))

        self.assertTrue(
            template_paths,
            "Dependabot templates must include at least one public template. "
            "WHY: consuming repos need copyable starting points for known repo classes. "
            "HOW: restore templates/dependabot/*.yml.",
        )
        for path in template_paths:
            with self.subTest(path=path.name):
                loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
                ecosystems = [
                    update.get("package-ecosystem")
                    for update in loaded.get("updates", [])
                    if isinstance(update, dict)
                ]

                self.assertEqual(
                    loaded.get("version"),
                    2,
                    f"{path.name} must be a Dependabot v2 config. "
                    "WHY: all public templates should be directly copyable. "
                    f"HOW: set version: 2 in {path}.",
                )
                self.assertIn(
                    "github-actions",
                    ecosystems,
                    f"{path.name} must include GitHub Actions coverage. "
                    "WHY: every known repo class has workflow or action dependency surfaces. "
                    f"HOW: add a github-actions update block to {path}.",
                )


if __name__ == "__main__":
    unittest.main()
