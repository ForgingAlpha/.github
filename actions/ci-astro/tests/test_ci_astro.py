"""Legacy command behavior and central missing-tool refusal."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[3]
HELPER = ROOT / 'actions/ci-astro/scripts/check_astro.sh'
ACTION = HELPER.parents[1]
STEPS = yaml.safe_load((ACTION / 'action.yml').read_text())['runs']['steps']


class AstroCoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        (self.bin / 'python3').symlink_to(sys.executable)
        self.log = self.root / 'commands'
        self.stub = '#!/bin/sh\nprintf "%s|%s|%s\\n" "${0##*/}" "$*" "$PWD" >> "$COMMAND_LOG"\nexit "${STUB_EXIT:-0}"\n'
        for name in ('npm', 'npx'):
            file = self.bin / name
            file.write_text(self.stub)
            file.chmod(0o755)
        self.env = dict(os.environ, PATH=str(self.bin) + ':' + os.environ['PATH'], COMMAND_LOG=str(self.log))

    def invoke(self, mode, step, *args, failure=False):
        return subprocess.run(['bash', str(HELPER), mode, step, *args], cwd=self.root,
                              env=dict(self.env, STUB_EXIT='9' if failure else '0'), capture_output=True)

    def test_legacy_exact_argv_cwd_and_failure(self):
        for step, expected in [('install', 'npm|ci'), ('format', 'npx|prettier --check .'),
                               ('lint', 'npx|eslint --max-warnings 0 .'), ('types', 'npx|astro check'), ('build', 'npm|run build')]:
            self.assertEqual(self.invoke('legacy', step).returncode, 0)
            self.assertEqual(self.log.read_text().splitlines()[-1], expected + '|' + str(self.root))
            self.assertNotEqual(self.invoke('legacy', step, failure=True).returncode, 0)

    def test_central_tools_never_download_and_missing_tool_refuses(self):
        for step in ('format', 'lint', 'types'):
            self.assertNotEqual(self.invoke('central', step).returncode, 0)
        self.assertFalse(self.log.exists())
        tools = self.root / 'node_modules/.bin'
        tools.mkdir(parents=True)
        for tool in ('prettier', 'eslint', 'astro'):
            file = tools / tool
            file.write_text(self.stub)
            file.chmod(0o755)
        for step in ('format', 'lint', 'types'):
            self.assertEqual(self.invoke('central', step).returncode, 0)
        self.assertNotIn('npx|', self.log.read_text())

    def test_only_selected_script_identifier_is_forwarded(self):
        self.assertEqual(self.invoke('central', 'script', 'test:unit').returncode, 0)
        self.assertIn('npm|run test:unit|', self.log.read_text())
        before = self.log.read_text()
        for name in ('--if-present', 'test;touch marker', '', '../../evil'):
            self.assertNotEqual(self.invoke('central', 'script', name).returncode, 0)
        self.assertEqual(before, self.log.read_text())
        self.assertNotEqual(self.invoke('legacy', 'script', 'test').returncode, 0)

    def test_wrapper_preserves_defaults_setup_and_every_language_step(self):
        action = yaml.safe_load((ACTION / 'action.yml').read_text())
        steps = action['runs']['steps']
        self.assertEqual(action['inputs']['github-actions-mode']['default'], 'changed')
        self.assertNotIn('omit-common', action['inputs'])
        setup = next(s for s in steps if s.get('uses', '').startswith('actions/setup-node@'))
        self.assertEqual(setup['uses'], 'actions/setup-node@949feb2413d6458794dcd2491c4babbbce0c15c1')
        self.assertEqual(setup['with'], {'node-version-file': '.node-version', 'package-manager-cache': False})
        names = [s['name'] for s in steps]
        self.assertEqual(names[names.index(setup['name'])-1:names.index('Install dependencies')+1],
                         ['Read exact Node and npm versions', setup['name'], 'Install declared npm and verify both versions', 'Install dependencies'])
        self.assertNotIn('mise', str(steps))
        cores = [s for s in steps if 'check_astro.sh' in s.get('run', '')]
        self.assertEqual(len(cores), 5)
        self.assertTrue(all('legacy' in s['run'] and s['working-directory'] == '${{ inputs.working-directory }}' for s in cores))

    def test_reads_only_native_declarations_for_the_selected_package(self):
        package = self.root / 'site'
        package.mkdir()
        output = self.root / 'outputs'
        read = next(s for s in STEPS if s.get('id') == 'runtime')
        self.assertEqual(read['working-directory'], '${{ inputs.working-directory }}')
        for legacy in (False, True):
            manifest = {'packageManager': 'npm@12.2.3'}
            if legacy:
                manifest['engines'] = {'node': '99.x'}
                for name in ('mise.toml', 'mise.lock'):
                    (self.root / name).write_text('obsolete contents')
            (package / 'package.json').write_text(json.dumps(manifest))
            (self.root / '.node-version').write_bytes(b'24.18.0\r\n')
            output.write_text('')
            result = subprocess.run(['bash', '-ec', read['run']], cwd=package, capture_output=True,
                                    env=dict(self.env, GITHUB_ACTION_PATH=str(ACTION), GITHUB_OUTPUT=str(output),
                                             GITHUB_WORKSPACE=str(self.root)))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(output.read_text(), 'node=24.18.0\nnpm=12.2.3\n')

    def test_invalid_or_missing_declarations_fail_before_setup(self):
        node = self.root / '.node-version'
        package = self.root / 'package.json'
        cases = [(raw, {'packageManager': 'npm@12.2.3'}, '.node-version') for raw in
                 (None, '24', 'v24.18.0', '24.018.0', '24.18.0\n\n', '24.18.0-rc.1', ' 24.18.0')]
        manifests = [None, {}, [], {'engines': {'npm': '12.2.3'}}]
        manifests.extend({'packageManager': value} for value in
                         (None, 12, 'yarn@12.2.3', 'npm@latest', 'npm@^12.2.3', 'npm@12.2', 'npm@12.2.3+sha', 'npm@12.2.3\n'))
        cases.extend(('24.18.0', manifest, 'package.json') for manifest in manifests)
        for raw, manifest, diagnostic in cases:
            with self.subTest(node=raw, package=manifest):
                if raw is None:
                    node.unlink(missing_ok=True)
                else:
                    node.write_text(raw)
                if manifest is None:
                    package.unlink(missing_ok=True)
                else:
                    package.write_text(json.dumps(manifest))
                result = subprocess.run([sys.executable, '-I', str(ACTION / 'scripts/read_runtime.py'), str(node)],
                                        cwd=self.root, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(diagnostic, result.stderr)
                self.assertEqual(result.stdout, '')

    def test_exact_npm_install_and_both_observed_versions_gate_dependency_installation(self):
        step = next(s for s in STEPS if s['name'] == 'Install declared npm and verify both versions')
        self.assertEqual(step['env'], {'DECLARED_NODE': '${{ steps.runtime.outputs.node }}',
                                       'DECLARED_NPM': '${{ steps.runtime.outputs.npm }}'})
        (self.bin / 'npm').write_text('#!/bin/sh\necho "npm $*" >> "$COMMAND_LOG"\n'
                                     'if [ "$1" = --version ]; then echo "$ACTUAL_NPM"; else exit "$INSTALL_EXIT"; fi\n')
        node = self.bin / 'node'
        node.write_text('#!/bin/sh\necho "node $*" >> "$COMMAND_LOG"\necho "$ACTUAL_NODE"\n')
        node.chmod(0o755)
        for actual_node, actual_npm, install_exit, success in (
                ('v24.18.0', '12.2.3', 0, True), ('v24.18.1', '12.2.3', 0, False),
                ('v24.18.0', '12.2.4', 0, False), ('v24.18.0', '12.2.3', 1, False)):
            with self.subTest(node=actual_node, npm=actual_npm, install=install_exit):
                self.log.write_text('')
                env = dict(self.env, DECLARED_NODE='24.18.0', DECLARED_NPM='12.2.3', ACTUAL_NODE=actual_node,
                           ACTUAL_NPM=actual_npm, INSTALL_EXIT=str(install_exit))
                result = subprocess.run(['bash', '-ec', step['run']], cwd=self.root, env=env, capture_output=True)
                self.assertEqual(result.returncode == 0, success)
                expected = ['npm install --global npm@12.2.3']
                if not install_exit:
                    expected.extend(['node --version', 'npm --version'])
                self.assertEqual(self.log.read_text().splitlines(), expected)
