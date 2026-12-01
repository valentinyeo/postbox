import contextlib
import copy
import hashlib
import io
import json
import os
import re
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml


ROOT = Path(__file__).resolve().parents[1]


class JourneyRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in ['tools/verify-wazig', '.claude/skills/verify-wazig', 'src']:
            shutil.copytree(ROOT / name, self.root / name, ignore=shutil.ignore_patterns('__pycache__'))
        for name in ['tools/check_private_markers.py', '.github/workflows/verify.yml', 'CHANGELOG.md']:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        self.tools = self.root / 'tools/verify-wazig'
        self.registry_path = self.tools / 'journeys.json'
        self.registry = json.loads(self.registry_path.read_text())
        self.workflow = yaml.safe_load((self.root / '.github/workflows/verify.yml').read_text())

    def save_registry(self):
        self.registry_path.write_text(json.dumps(self.registry))

    def check_map(self):
        return subprocess.run([sys.executable, str(self.tools / 'check-map.py')], cwd=self.root,
                              capture_output=True, text=True)

    def assert_map_passes(self):
        result = self.check_map()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('JOURNEY REGISTRY VERIFIED', result.stdout)

    def plan(self, event='schedule', feature='search'):
        step = next(step for step in self.workflow['jobs']['plan']['steps'] if step.get('id') == 'matrix')
        output = self.root / 'plan-output'
        output.write_text('')
        result = subprocess.run([sys.executable, '-c', step['run']], cwd=self.root, capture_output=True,
                                text=True, env=dict(os.environ, EVENT_NAME=event, FEATURE=feature, GITHUB_OUTPUT=str(output)))
        return result, output.read_text()

    def test_pr_map_rejects_unknown_journeys(self):
        path = self.tools / 'pr-journeys.json'
        mapping = json.loads(path.read_text())
        mapping['paths']['src/example'] = ['not-a-journey']
        path.write_text(json.dumps(mapping))
        self.assertIn('unknown mapped PR journey', self.check_map().stderr)

    def test_pr_plan_selects_default_and_changed_features(self):
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        subprocess.run(['git', '-C', str(self.root), 'config', 'user.email', 'fixture@example.invalid'], check=True)
        subprocess.run(['git', '-C', str(self.root), 'config', 'user.name', 'Fixture'], check=True)
        subprocess.run(['git', '-C', str(self.root), 'add', 'src/audio.zig'], check=True)
        subprocess.run(['git', '-C', str(self.root), 'commit', '-qm', 'fixture'], check=True)
        base = subprocess.check_output(['git', '-C', str(self.root), 'rev-parse', 'HEAD'], text=True).strip()
        (self.root / 'src/paste_image.zig').write_text('fixture')
        subprocess.run(['git', '-C', str(self.root), 'add', 'src/paste_image.zig'], check=True)
        subprocess.run(['git', '-C', str(self.root), 'commit', '-qm', 'change'], check=True)
        step = next(step for step in self.workflow['jobs']['plan']['steps'] if step.get('id') == 'matrix')
        output = self.root / 'plan-output'
        env = dict(os.environ, EVENT_NAME='pull_request', FEATURE='search', BASE_SHA=base,
                   GITHUB_OUTPUT=str(output), RUNNER_TEMP=str(self.root))
        result = subprocess.run([sys.executable, '-c', step['run']], cwd=self.root, capture_output=True,
                                text=True, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        outputs = dict(line.split('=', 1) for line in output.read_text().splitlines())
        self.assertEqual(set(outputs), {'matrix', 'needed', 'visible', 'video'})
        self.assertEqual(outputs['needed'], 'true')
        self.assertEqual(outputs['visible'], 'true')
        self.assertEqual(outputs['video'], 'true')
        names = {row['feature'] for row in json.loads(outputs['matrix'])['include']}
        self.assertEqual(names, {'search', 'voice', 'reply', 'paste-image'})
        mapping_path = self.tools / 'pr-journeys.json'
        mapping = json.loads(mapping_path.read_text())
        mapping['max_journeys'] = 3
        mapping_path.write_text(json.dumps(mapping))
        result = subprocess.run([sys.executable, '-c', step['run']], cwd=self.root, capture_output=True,
                                text=True, env=env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('PR journey limit exceeded', result.stderr)

    def test_current_registry_passes(self):
        self.assert_map_passes()

    def test_public_journey_guide_is_required_and_has_the_same_sections(self):
        path = self.tools / 'FEATURE-MAP.md'
        original = path.read_text()
        for changed in [original.split('## Journey: real-size', 1)[0],
                        original.replace('### Gotchas', '### Missing section'),
                        original.replace('feature=real-size', 'feature=missing-journey')]:
            with self.subTest(changed=changed[-80:]):
                path.write_text(changed)
                self.assertNotEqual(self.check_map().returncode, 0)
        path.write_text(original)
        self.assert_map_passes()

    def test_removed_archive_commands_and_jobs_fail_map(self):
        path = self.root / 'src/main.zig'
        original = path.read_text()
        for removed in ['resurface_probe', 'enqueueResurfaceProbe', 'applyResurfaceProbe',
                        'command_keep_archived', 'toggleKeepArchived', 'Archive and keep archived', 'Allow resurfacing']:
            with self.subTest(removed=removed):
                path.write_text(original + f'\nconst removed_archive_path = "{removed}";\n')
                self.assertIn('removed archive resurfacing path or command', self.check_map().stderr)
        path.write_text(original)
        self.assert_map_passes()

    def test_build_source_section_markers_still_exist_in_order(self):
        build = (ROOT / 'build.zig').read_text()
        source = (ROOT / 'src/main.zig').read_text()
        markers = re.findall(r'sourceSection\(("(?:[^"\\]|\\.)*"), ("(?:[^"\\]|\\.)*")\)', build)
        self.assertTrue(markers)
        for start, end in markers:
            start, end = json.loads(start), json.loads(end)
            with self.subTest(start=start, end=end):
                position = source.index(start)
                self.assertGreaterEqual(source.index(end, position + len(start)), position + len(start))

    def test_main_added_journeys_keep_fixture_modes_and_checks(self):
        entries = {row['name']: row for row in self.registry['journeys']}
        bulk = entries['archive-bulk']
        self.assertTrue(bulk['pr'] and bulk['provider'])
        self.assertEqual(bulk['prepare'], entries['archive']['prepare'])
        self.assertIsNone(bulk['hub'])
        media = entries['media-fit']
        self.assertTrue(media['pr'] and media['evidence'])
        self.assertEqual((media['hub'], media['chats']), ('media-fit', 1))
        self.assertEqual(media['hub_handler']['class'], 'MediaFitHandler')
        self.assertEqual(media['library'], 'media-fit.ps1')
        self.assertEqual(media['validator'], dict(file='check-media-fit-evidence.py', function='check_media_fit'))
        passage = entries['passage-copy']
        self.assertTrue(passage['pr'] and passage['evidence'])
        self.assertEqual((passage['hub'], passage['chats']), ('passage-copy', 2))
        self.assertEqual(passage['hub_handler']['class'], 'PassageCopyHandler')
        validator = (self.tools / passage['validator']['file']).read_text()
        self.assertIn("assert timestamps == sorted(timestamps) and len(set(timestamps)) == 7", validator)
        self.assertIn("assert check['actual'] == check['expected'] == '\\r\\n'.join(blocks)", validator)
        self.assertIn("assert actions.count('held drag beyond canvas 1024 bottom') == 2", validator)
        self.assertIn('check-chat-rows.ps1', (self.root / '.github/workflows/verify.yml').read_text())

    def test_main_added_journey_configuration_regressions_fail(self):
        entries = {row['name']: row for row in self.registry['journeys']}
        for name, key, broken in [('archive-bulk', 'provider', False), ('archive-bulk', 'pr', False),
                                  ('archive-bulk', 'prepare', 'prepare-menus.ps1'),
                                  ('passage-copy', 'evidence', False), ('passage-copy', 'pr', False),
                                  ('passage-copy', 'chats', 3), ('passage-copy', 'hub', 'wrong-mode'),
                                  ('passage-copy', 'hub_handler', dict(file='fake-hub.py', **{'class': 'Handler'})),
                                  ('media-fit', 'pr', False), ('media-fit', 'evidence', False),
                                  ('media-fit', 'chats', 2), ('media-fit', 'hub', 'wrong-mode'),
                                  ('media-fit', 'hub_handler', dict(file='fake-hub.py', **{'class': 'Handler'})),
                                  ('media-fit', 'validator', dict(file='evidence-voice.py'))]:
            with self.subTest(name=name, key=key):
                original = entries[name][key]
                entries[name][key] = broken
                self.save_registry()
                self.assertNotEqual(self.check_map().returncode, 0)
                entries[name][key] = original
        self.save_registry()
        self.assert_map_passes()

    def test_removed_chat_rows_workflow_check_fails(self):
        path = self.root / '.github/workflows/verify.yml'
        path.write_text(path.read_text().replace('check-chat-rows.ps1', 'missing-rows.ps1'))
        self.assertNotEqual(self.check_map().returncode, 0)

    def test_registry_entry_without_wiring_fails(self):
        row = copy.deepcopy(self.registry['journeys'][0])
        row.update(name='extra-journey', script='journey-extra-journey.ps1')
        self.registry['journeys'].append(row)
        self.save_registry()
        result = self.check_map()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('feature maps must match', result.stderr)

    def test_removed_fake_hub_switch_fails(self):
        path = self.tools / 'fake-hub.py'
        path.write_text(path.read_text().replace('for mode in journeys:\n',
            "for mode in journeys:\n        if mode == 'mixed-lid':\n            continue\n"))
        result = self.check_map()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('missing fake-hub switch', result.stderr)
        self.assertIn('mixed-lid', result.stderr)

    def test_unregistered_fake_hub_mode_or_support_option_fails(self):
        path = self.tools / 'fake-hub.py'
        original = path.read_text()
        anchor = "    return parser, journeys\n"
        for addition in ("    modes.add_argument('--unregistered', dest='mode', action='store_const', const='unregistered')\n",
                         "    parser.add_argument('--unregistered-support')\n"):
            with self.subTest(addition=addition):
                path.write_text(original.replace(anchor, addition + anchor))
                result = self.check_map()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('fake-hub', result.stderr)
        path.write_text(original)

    def test_missing_map_script_handler_or_validator_fails(self):
        paths = ['.claude/skills/verify-wazig/features/search.md',
                 'tools/verify-wazig/journey-search.ps1',
                 'tools/verify-wazig/check-signal-evidence.py']
        for filename in paths:
            with self.subTest(filename=filename):
                path = self.root / filename
                original = path.read_bytes()
                path.unlink()
                self.assertNotEqual(self.check_map().returncode, 0)
                path.write_bytes(original)
        path = self.tools / 'fake-hub.py'
        path.write_text(path.read_text().replace('class MixedLidHandler(Handler):', 'class MissingHandler(Handler):'))
        result = self.check_map()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('missing fake-hub handler', result.stderr)

    def test_unregistered_map_and_duplicate_names_fail(self):
        path = self.root / '.claude/skills/verify-wazig/features/extra.md'
        path.write_text('unregistered')
        self.assertNotEqual(self.check_map().returncode, 0)
        path.unlink()
        self.registry['journeys'].append(self.registry['journeys'][0])
        self.save_registry()
        self.assertIn('duplicate or empty registry journeys', self.check_map().stderr)

    def test_hand_maintained_catalogs_fail(self):
        for filename in ['SKILL.md', 'INDEX.md', 'features/README.md']:
            with self.subTest(filename=filename):
                path = self.root / '.claude/skills/verify-wazig' / filename
                original = path.read_text()
                path.write_text(original + '\n| [search](search.md) | hand-maintained |\n')
                self.assertIn('hand-maintained journey table', self.check_map().stderr)
                path.write_text(original)

    def test_a_red_run_counts_only_after_launch_and_doctor(self):
        run = (self.tools / 'run.ps1').read_text()
        doctor = run.index('    Invoke-Doctor $session\n')
        marker = run.index("    'JOURNEY STARTED' | Set-Content (Join-Path $Evidence 'journey-started.txt')\n")
        self.assertEqual(marker, doctor + len('    Invoke-Doctor $session\n'))
        planted = yaml.safe_load((ROOT / '.github/workflows/planted.yml').read_text())['jobs']['planted']['steps']
        script = next(step for step in planted if step.get('name') == 'Classify planted failure')['run']
        self.assertIn('tools/verify-wazig/classify-red.ps1', script)
        classifier = (self.tools / 'classify-red.ps1').read_text()
        self.assertIn('classify_red.py', classifier)
        self.assertIn('$LASTEXITCODE -ne 0', classifier)
        self.assertIn('exit 0', script)

    def test_plan_yaml_and_nightly_matrix(self):
        verify = self.workflow['jobs']['verify']
        self.assertEqual(verify['needs'], ['plan', 'candidate'])
        self.assertEqual(verify['strategy']['matrix'], '${{ fromJSON(needs.plan.outputs.matrix) }}')
        evidence = next(step for step in verify['steps'] if step.get('name') == 'Validate surviving journey evidence')
        self.assertEqual(evidence['if'], "matrix.evidence && steps.drive.outcome == 'success'")
        result, output = self.plan()
        self.assertEqual(result.returncode, 0, result.stderr)
        matrix = json.loads(output.removeprefix('matrix='))
        self.assertEqual(matrix['include'], [dict(feature=row['name'], evidence=row['evidence'])
                                            for row in self.registry['journeys']])
        self.assertEqual(json.loads(result.stdout), matrix)

    def test_plan_dispatch_accepts_every_registered_name_and_rejects_unknown(self):
        for row in self.registry['journeys']:
            with self.subTest(name=row['name']):
                result, output = self.plan('workflow_dispatch', row['name'])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(output.removeprefix('matrix=')),
                                 dict(include=[dict(feature=row['name'], evidence=row['evidence'])]))
        for name in ['unknown-journey', "search'); throw 'invalid", 'Search']:
            result, output = self.plan('workflow_dispatch', name)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Unknown verification journey:', result.stderr)
            self.assertEqual(output, '')

    def test_wrong_verification_triggers_fail_map(self):
        path = self.root / '.github/workflows/verify.yml'
        original = path.read_text()
        for changed in [original.replace('  schedule:', '  push:'),
                        original.replace('  pull_request:', '  pull_request_target:', 1),
                        original.replace('selected = journeys', "selected = [row for row in journeys if row['pr']]")]:
            with self.subTest(changed=changed != original):
                self.assertNotEqual(changed, original)
                path.write_text(changed)
                self.assertNotEqual(self.check_map().returncode, 0)
        path.write_text(original)

    def test_plan_without_plan_matrix_fails_map(self):
        path = self.root / '.github/workflows/verify.yml'
        path.write_text(path.read_text().replace('fromJSON(needs.plan.outputs.matrix)', 'fromJSON(inputs.feature)'))
        self.assertIn('verify must use plan-job matrix', self.check_map().stderr)

    def test_journey_leg_rebuilding_the_shared_candidate_fails_map(self):
        path = self.root / '.github/workflows/verify.yml'
        original = path.read_text()
        build = 'zig build -Dtarget=x86_64-windows-gnu --release=small -Dversion=0.0.526\n'
        verify = original.index('  verify:\n')
        cases = [
            (original.replace('    needs: [plan, candidate]', '    needs: plan'),
             'verify must depend on plan and the shared candidate build'),
            (original[:verify] + original[verify:].replace('    steps:\n', '    steps:\n      - run: ' + build, 1),
             'a journey leg must not build the candidate desktop'),
            (original.replace('name: Postbox-candidate', 'name: Postbox-build'), 'verify must consume the shared candidate build'),
            (original.replace("  native-tests:\n    runs-on: windows-latest\n", ''),
             'missing shared native Windows test job'),
        ]
        for changed, expected in cases:
            with self.subTest(expected=expected):
                self.assertNotEqual(changed, original)
                path.write_text(changed)
                result = self.check_map()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(expected, result.stderr)
        path.write_text(original)
        self.assert_map_passes()

    def test_all_fake_hub_switches_select_registered_handlers(self):
        namespace = runpy.run_path(str(self.tools / 'fake-hub.py'))
        parser, journeys = namespace['journey_parser']()
        for mode, row in journeys.items():
            with self.subTest(mode=mode):
                args = parser.parse_args(['--' + mode, '--port-file', 'port', '--log', 'log'])
                self.assertEqual(args.mode, mode)
                self.assertIsNone(args.snapshot_root)
                with_root = parser.parse_args(['--' + mode, '--port-file', 'port', '--log', 'log', '--snapshot-root', 'snapshot'])
                self.assertEqual((with_root.mode, with_root.snapshot_root), (mode, Path('snapshot')))
                config = row['hub_handler']
                loaded = namespace if config['file'] == 'fake-hub.py' else runpy.run_path(str(self.tools / config['file']), init_globals=namespace)
                self.assertIn(config['class'], loaded)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(['--mixed-lid', '--voice', '--port-file', 'port', '--log', 'log'])

    def test_new_journey_only_changes_registry_and_own_files(self):
        before = {str(path.relative_to(self.root)): hashlib.sha256(path.read_bytes()).hexdigest()
                  for path in self.root.rglob('*') if path.is_file()}
        row = dict(name='extra-journey', pr=True, evidence=True, hub='extra-mode', chats=7,
                   hub_handler={'file': 'extra-hub.py', 'class': 'ExtraHandler'},
                   script='journey-extra-journey.ps1', maximize=True,
                   validator={'file': 'check-extra-evidence.py', 'function': 'check_extra'})
        self.registry['journeys'].append(row)
        self.save_registry()
        (self.tools / row['script']).write_text("Assert-That $true 'Synthetic extra journey'\n")
        (self.tools / 'extra-hub.py').write_text('class ExtraHandler(Handler):\n    pass\n')
        (self.tools / 'check-extra-evidence.py').write_text(
            "def check_extra(folder):\n    assert (folder / 'extra-proof').read_text() == 'proof'\n    print('EXTRA EVIDENCE VERIFIED')\n")
        (self.root / '.claude/skills/verify-wazig/features/extra-journey.md').write_text(
            '# Extra journey\n\n## Sub-features\n\nSynthetic fixture.\n\n## How to get to it (user POV)\n\nSynthetic entry.\n\n'
            '## Driving it with PowerShell UI Automation\n\nDispatch feature=extra-journey.\n\n## Gotchas\n\nSynthetic only.\n')
        self.assert_map_passes()
        changed = [name for name, digest in before.items()
                   if hashlib.sha256((self.root / name).read_bytes()).hexdigest() != digest]
        self.assertEqual(changed, ['tools/verify-wazig/journeys.json'])
        result, output = self.plan()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(dict(feature='extra-journey', evidence=True), json.loads(output.removeprefix('matrix='))['include'])
        namespace = runpy.run_path(str(self.tools / 'fake-hub.py'))
        server = unittest.mock.Mock()
        server.server_port = 1234
        with patch.dict(os.environ, GITHUB_ACTIONS='true'), patch.object(sys, 'argv', ['fake-hub.py', '--extra-mode',
                '--port-file', str(self.root / 'port'), '--log', str(self.root / 'log')]), \
                patch.dict(namespace['main'].__globals__, ThreadingHTTPServer=server):
            namespace['main']()
        self.assertEqual(server.call_args.args[1].__name__, 'ExtraHandler')
        marker_namespace = runpy.run_path(str(self.root / 'tools/check_private_markers.py'))
        self.assertIn('.claude/skills/verify-wazig/features/extra-journey.md', marker_namespace['PUBLIC_SKILL_PATHS'])
        (self.root / 'session.json').write_text(json.dumps({'feature': 'extra-journey'}))
        (self.root / 'extra-proof').write_text('proof')
        result = subprocess.run([sys.executable, str(self.tools / 'check-evidence.py'), str(self.root)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('EXTRA EVIDENCE VERIFIED', result.stdout)
        (self.root / 'extra-proof').unlink()
        self.assertNotEqual(subprocess.run([sys.executable, str(self.tools / 'check-evidence.py'), str(self.root)],
                                          capture_output=True).returncode, 0)


class HubWakeRefreshEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.check = runpy.run_path(str(ROOT / 'tools/verify-wazig/check-hub-wake-refresh-evidence.py'))['check_hub_wake_refresh']
        self.png = runpy.run_path(str(ROOT / 'tools/verify-wazig/check-workspace-icons.py'))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        for name, value in {
            'session.json': {'sha256': 'fixture-hash', 'commit': 'fixture-commit'},
            'wake-resume.json': {'resume_ms': 37, 'chat_pulls': 4},
            'safety-poll.json': {'poll_ms': 65000, 'chat_pulls': 6},
            'poll.messages.json': {'messages': [{'id': 'POLL-ROW'}]},
            'sync-line.json': {'caught_up': {'state': 'caught_up', 'line': 'Up to date \u00b7 08:45', 'rect': [2, 2, 22, 12]},
                               'offline': {'state': 'offline', 'line': 'Offline \u00b7 last sync 08:45', 'rect': [2, 2, 30, 16]},
                               'retries': [1000, 2000, 4000, 8000], 'reconnected_requests': 2},
        }.items():
            (self.folder / name).write_text(json.dumps(value))
        self.screen('sync-caught-up.png', 40)
        self.screen('sync-offline.png', 90)
        (self.folder / 'hub-proof.log').write_text('hub-wake-refresh wake-resume PASS\nhub-wake-refresh safety-poll PASS\n'
                                                  'hub-wake-refresh retry-backoff PASS\nhub-wake-refresh sync-line PASS\n')
        rows = [{'path': path, 'status': 200} for path in ('/fixture/mute-sse', '/fixture/stale-row', '/fixture/drop-events', '/fixture/restore-events')]
        rows.append({'path': '/v1/events', 'status': 503})
        rows.append({'method': 'SSE', 'path': '/v1/events', 'id': 1, 'kind': 'reset'})
        (self.folder / 'bridge-requests.jsonl').write_text('\n'.join(json.dumps(row) for row in rows))

    def screen(self, name, dark):
        rows = [[(255, 255, 255)] * 32 for _ in range(20)]
        for index in range(dark):
            rows[3 + index // 26][3 + index % 26] = (0, 0, 0)
        self.png['write_png'](self.folder / name, rows)

    def test_resume_and_another_minute_pull_pass(self):
        self.check(self.folder)

    def test_resume_pull_alone_is_not_a_minute_pull(self):
        (self.folder / 'safety-poll.json').write_text(json.dumps({'poll_ms': 65000, 'chat_pulls': 4}))
        with self.assertRaises(AssertionError):
            self.check(self.folder)

    def test_zero_counted_resume_pulls_are_rejected(self):
        (self.folder / 'wake-resume.json').write_text(json.dumps({'resume_ms': 37, 'chat_pulls': 0}))
        with self.assertRaises(AssertionError):
            self.check(self.folder)

    def test_repeated_or_flat_retry_waits_are_rejected(self):
        evidence = json.loads((self.folder / 'sync-line.json').read_text())
        evidence['retries'] = [1000, 2000, 2000, 4000]
        (self.folder / 'sync-line.json').write_text(json.dumps(evidence))
        with self.assertRaises(AssertionError):
            self.check(self.folder)

    def test_single_event_stream_connection_is_rejected(self):
        evidence = json.loads((self.folder / 'sync-line.json').read_text())
        evidence['reconnected_requests'] = 1
        (self.folder / 'sync-line.json').write_text(json.dumps(evidence))
        with self.assertRaises(AssertionError):
            self.check(self.folder)

    def test_sync_line_needs_drawn_text(self):
        self.screen('sync-offline.png', 0)
        with self.assertRaises(AssertionError):
            self.check(self.folder)


class HubArchiveEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.checker = runpy.run_path(str(ROOT / 'tools/verify-wazig/check-hub-archive-evidence.py'))

    def fixture(self):
        c = self.checker
        def write(chat, archived):
            return dict(method='POST', wire_path='/v1/wazig/archive', status=200, body=dict(chat=chat, archived=archived))
        return [write(c['PLAIN_REACTED'], True), write(c['PLAIN_REACTED'], False), write(c['PLAIN_REACTED'], True),
                dict(method='POST', wire_path='/fixture/phone-unarchive'),
                dict(method='GET', wire_path='/v1/wazig/chats', rows=[dict(jid=c['PLAIN_REACTED'], archived=False)]),
                write(c['PLAIN_NEWER'], True), dict(method='POST', wire_path='/fixture/plain-incoming'),
                dict(method='GET', wire_path='/v1/wazig/chats', rows=[dict(jid=c['PLAIN_NEWER'], archived=False)]),
                write(c['OTHER'], True), write(c['PLAIN_NEWER'], True), write(c['PLAIN_REACTED'], True),
                write(c['PLAIN_REACTED'], False), write(c['PLAIN_REACTED'], True)]

    def test_provider_actions_and_phone_events(self):
        self.checker['check_provider_requests'](self.fixture())

    def test_missing_or_failed_provider_write_is_rejected(self):
        for index, row in enumerate(self.fixture()):
            if row['wire_path'] != '/v1/wazig/archive':
                continue
            for failure in ('missing', 'failed'):
                rows = self.fixture()
                if failure == 'missing':
                    rows.pop(index)
                else:
                    rows[index]['status'] = 502
                with self.assertRaises(AssertionError):
                    self.checker['check_provider_requests'](rows)

    def test_kept_and_telegram_writes_are_rejected(self):
        for chat in (self.checker['GROUP'], self.checker['TELEGRAM']):
            rows = self.fixture()
            rows.append(dict(method='POST', wire_path='/v1/wazig/archive', status=200, body=dict(chat=chat, archived=True)))
            with self.assertRaisesRegex(AssertionError, 'KEPT_AND_OTHER_PROVIDERS_STAY_LOCAL'):
                self.checker['check_provider_requests'](rows)

    def test_missing_phone_or_incoming_state_is_rejected(self):
        for index in (4, 7):
            rows = self.fixture()
            rows[index]['rows'][0]['archived'] = True
            with self.assertRaises(AssertionError):
                self.checker['check_provider_requests'](rows)


class HubLocalArchiveJourneyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def fixture(self, provider, version='0.0.526'):
        title = provider.title()
        chat = 'telegram:user:1001' if provider == 'telegram' else 'signal:fixture-contact'
        limited = 'telegram:user:1002' if provider == 'telegram' else 'signal:fixture-limited'
        count = 5 if provider == 'telegram' else 4
        message = '1001' if provider == 'telegram' else 'fixture-sender:1001'
        other_ids = [limited, 'telegram:user:9001', 'telegram:chat:2001', 'telegram:channel:3001'] if provider == 'telegram' else [limited, 'signal:fixture-captcha', 'signal:fixture-group']
        rows = [dict(id=identity, provider=provider, view_account=provider, archived=False, saved=identity == 'telegram:user:9001', unread=False) for identity in [chat, *other_ids]]
        gates = ['linked-chats', 'history', 'mark-read', 'media', 'react', 'send-text', 'send-file', 'live-events', 'limited', 'local-archive-unarchive']
        if provider == 'telegram':
            gates += ['avatars', 'reply']
        else:
            gates += ['captcha', 'inbox']
        data = {
            'session.json': dict(feature=provider, sha256='fixture', commit='fixture', expected_version=version, pid=1234),
            'doctor.json': dict(version=version),
            'result.json': dict(feature=provider, status='passed'),
            'marks.json': dict(brand_blue_pixels=21),
            'palette.json': ['Show Telegram'],
            'telegram-avatars-layout.json': dict(ids=[row['id'] for row in rows]),
            'file.json': dict(sha256='fixture-file', size=10),
            'side-effects.json': dict(pending_sends=0, pending_archives=0, sync='stopped', slack_connected=False,
                                      production_preferences_absent=True, whatsapp_store_absent=True, telegram_store_absent=True),
        }
        if provider == 'telegram':
            for phase in ('before-clear', 'after-clear', 'after-palette', 'before-archive'):
                selected = limited if phase in ('before-clear', 'after-clear') else chat
                data[f'telegram-archive-{phase}.json'] = dict(
                    phase=phase, foreground_hwnd=100, foreground_process_id=1234, gui_thread_ok=True, gui_thread_id=12,
                    focused_hwnd=101, focused_process_id=1234, focused_native_process_id=1234,
                    focused_class='RICHEDIT50W', focused_automation_id='1032', focused_text='',
                    composer_hwnd=101, composer_process_id=1234, composer_class='RICHEDIT50W',
                    composer_automation_id='1032', composer_text='', selected=dict(id=selected), bulk_selected_count=0)
        names = ['linked', 'history', 'read', 'reacted', 'text', 'file', 'live', 'limited', 'after', 'archived-inbox', 'archived', 'unarchived-archive']
        names += ['reply'] if provider == 'telegram' else ['captcha']
        for name in names:
            selected_rows = copy.deepcopy(rows)
            if name == 'archived-inbox':
                selected_rows = selected_rows[1:]
            elif name == 'archived':
                selected_rows = [dict(rows[0], archived=True)]
            elif name == 'unarchived-archive':
                selected_rows = []
            data[f'{name}.state.json'] = dict(version=version, view=provider, current_view=dict(provider=provider, account=provider, label=title, inbox=False),
                                            chat_count=len(selected_rows), show_archived=name in ('archived', 'unarchived-archive'),
                                            pending_archives=0, pending_sends=0, theme='amoled', selected=dict(id=chat))
            data[f'{name}.chats.json'] = dict(total=len(selected_rows), chats=selected_rows)
            (self.folder / f'{name}.png').write_bytes(b'\x89PNG\r\n\x1a\n' + bytes(10000))
            (self.folder / f'{name}.uia.txt').write_text(f'MessagesZig | {title} - Postbox v{version}')
        if provider == 'signal':
            data['inbox.state.json'] = dict(version=version, view='inbox', current_view=dict(provider='', account='', label='Combined inbox', inbox=True), chat_count=len(rows))
            data['inbox.chats.json'] = dict(total=len(rows), chats=copy.deepcopy(rows))
            (self.folder / 'inbox.png').write_bytes(b'\x89PNG\r\n\x1a\n' + bytes(10000))
        data['history.messages.json'] = dict(chat=dict(id=chat), messages=[dict(id=message.replace('1001', '1000'), text=f'Synthetic {title} history')])
        data['reacted.messages.json'] = dict(messages=[dict(id=message, reaction='\U0001f44d')])
        data['live.messages.json'] = dict(messages=[dict(id=message.replace('1001', '1002'), text=f'Synthetic {title} live')])
        requests = [dict(method='POST', path='/v1/wazig/mark-read', body=dict(chat=chat, message_id=message), status=200),
                    dict(method='GET', path='/v1/wazig/media/fixture', status=200),
                    dict(method='POST', path='/v1/wazig/react', body=dict(chat=chat, msg=message, emoji='\U0001f44d', client_id='fixture'), status=200),
                    dict(method='SSE', path='/v1/wazig/events', kind='message' if provider == 'telegram' else 'msg', chat=chat)]
        for name in ['text', 'file'] + (['reply'] if provider == 'telegram' else []):
            text = f'Synthetic {title} ' + ('outgoing' if name == 'text' else name)
            body = dict(chat=chat, text=text, reply_to=message if name == 'reply' else '', client_id='fixture')
            if name == 'file':
                body['file'] = 'fixture.png'
            requests.append(dict(method='POST', path='/v1/wazig/send', body=body, status=200, accepted=True,
                                 multipart=name == 'file', file_sha256='fixture-file', file_size=10))
            data[f'{name}.messages.json'] = dict(messages=[dict(text=text, from_me=True, media_type='image' if name == 'file' else '')])
        failures = [('limited', limited, 429, f'{provider} rate limited')]
        if provider == 'signal':
            failures.append(('captcha', 'signal:fixture-captcha', 403, 'signal captcha required'))
        for name, identity, code, reason in failures:
            requests.append(dict(method='POST', path='/v1/wazig/send', body=dict(chat=identity), status=code))
            data[f'{name}.messages.json'] = dict(chat=dict(id=identity), messages=[dict(send_state='failed', text=reason)])
        for row in requests:
            row['authorized'] = True
        self.requests = requests
        self.data = data
        self.chat = chat
        self.provider = provider
        self.checker = runpy.run_path(str(ROOT / f'tools/verify-wazig/check-{provider}-evidence.py'))
        keys = ['%2' if provider == 'telegram' else '%3', '%k', 'Compose message', 'Attach photo or file',
                f'Synthetic {title} outgoing', f'Synthetic {title} file', 'Synthetic rejected send', 'Like', '{ENTER}']
        if provider == 'telegram':
            keys += ['Verification Telegram']
        keys += ['^e', 'Show archived chats', '^e', 'Show inbox chats']
        if provider == 'telegram':
            keys += ['Reply to selected message', 'Synthetic Telegram reply']
        else:
            keys += ['%i']
        actions = ''.join(f'keys: {key}\n' for key in keys)
        if provider == 'telegram':
            actions = actions.replace('keys: Verification Telegram\n', 'telegram-clear: begin\ntelegram-clear: end\nkeys: Verification Telegram\n')
        (self.folder / 'actions.log').write_text(actions)
        (self.folder / 'hub-proof.log').write_text('\n'.join(f'{provider} {gate} PASS' for gate in gates))
        (self.folder / 'result.txt').write_text(f'JOURNEY PASSED: {provider}')
        (self.folder / 'cleanup.txt').write_text('CLEANUP PASSED:')

    def check(self):
        for name, value in self.data.items():
            (self.folder / name).write_text(json.dumps(value))
        (self.folder / 'bridge-requests.jsonl').write_text('\n'.join(json.dumps(row) for row in self.requests))
        check = self.checker[f'check_{self.provider}']
        with patch.dict(check.__globals__, check_avatar_pixels=lambda folder: None, check_avatar_requests=lambda folder, requests: None):
            check(self.folder)

    def test_both_local_archive_journeys_pass(self):
        for provider in ('telegram', 'signal'):
            with self.subTest(provider=provider):
                self.fixture(provider)
                self.check()

    def test_telegram_focus_and_bulk_observations_reject_wrong_input(self):
        for phase, field, value in [
            ('before-clear', 'focused_hwnd', 102),
            ('before-clear', 'focused_native_process_id', 9999),
            ('before-clear', 'foreground_process_id', 9999),
            ('before-clear', 'gui_thread_ok', False),
            ('before-clear', 'focused_automation_id', '1016'),
            ('after-clear', 'composer_text', 'not cleared'),
            ('after-clear', 'focused_hwnd', 102),
            ('after-clear', 'bulk_selected_count', 5),
            ('after-palette', 'selected', dict(id='telegram:user:1002')),
            ('before-archive', 'bulk_selected_count', 5),
        ]:
            with self.subTest(phase=phase, field=field):
                self.fixture('telegram')
                self.data[f'telegram-archive-{phase}.json'][field] = value
                with self.assertRaises(AssertionError):
                    self.check()

    def test_telegram_clear_requires_keys_only_for_nonempty_composer(self):
        marker = 'telegram-clear: begin\ntelegram-clear: end\n'
        key = 'keys: ^a{BACKSPACE}\n'
        for nonempty, logged in ((False, False), (True, True), (False, True), (True, False)):
            with self.subTest(nonempty=nonempty, logged=logged):
                self.fixture('telegram')
                before = self.data['telegram-archive-before-clear.json']
                before['composer_text'] = before['focused_text'] = 'retained draft' if nonempty else ''
                path = self.folder / 'actions.log'
                actions = path.read_text()
                if logged:
                    actions = actions.replace(marker, 'telegram-clear: begin\n' + key + 'telegram-clear: end\n')
                path.write_text(actions)
                if nonempty == logged:
                    self.check()
                else:
                    with self.assertRaises(AssertionError):
                        self.check()

    def test_telegram_clear_rejects_missing_or_reordered_boundaries(self):
        for replacement in ('', 'telegram-clear: end\ntelegram-clear: begin\n'):
            with self.subTest(replacement=replacement):
                self.fixture('telegram')
                path = self.folder / 'actions.log'
                path.write_text(path.read_text().replace('telegram-clear: begin\ntelegram-clear: end\n', replacement))
                with self.assertRaises(AssertionError):
                    self.check()

    def test_signal_chats_missing_from_combined_inbox_fail(self):
        for defect in ('empty', 'other-provider'):
            with self.subTest(defect=defect):
                self.fixture('signal')
                if defect == 'empty':
                    self.data['inbox.chats.json'] = dict(total=0, chats=[])
                    self.data['inbox.state.json']['chat_count'] = 0
                else:
                    for row in self.data['inbox.chats.json']['chats']:
                        row['provider'] = 'whatsapp'
                with self.assertRaises(AssertionError):
                    self.check()

    def test_telegram_exact_pr_and_release_versions_pass(self):
        for version in ('0.0.526', '0.9.203', '0.9.204'):
            with self.subTest(version=version):
                self.fixture('telegram', version)
                self.check()

    def test_telegram_wrong_title_control_or_capture_version_fails(self):
        for defect in ('title', 'control', 'capture'):
            with self.subTest(defect=defect):
                self.fixture('telegram', '0.9.204')
                if defect == 'title':
                    (self.folder / 'linked.uia.txt').write_text('MessagesZig | Telegram - Postbox v0.0.526')
                elif defect == 'control':
                    self.data['doctor.json']['version'] = '0.0.526'
                else:
                    self.data['linked.state.json']['version'] = '0.0.526'
                with self.assertRaises(AssertionError):
                    self.check()

    def test_any_archive_post_for_target_fails(self):
        for provider in ('telegram', 'signal'):
            for status in (200, 502):
                with self.subTest(provider=provider, status=status):
                    self.fixture(provider)
                    self.requests.append(dict(method='POST', path='/v1/wazig/archive', body=dict(chat=self.chat), status=status, authorized=True))
                    with self.assertRaisesRegex(AssertionError, 'must stay local'):
                        self.check()

    def test_missing_or_wrong_archive_transition_fails(self):
        for provider in ('telegram', 'signal'):
            for name in ('archived-inbox', 'archived', 'unarchived-archive', 'after'):
                for defect in ('wrong-row', 'pending', 'wrong-view', 'wrong-count'):
                    with self.subTest(provider=provider, name=name, defect=defect):
                        self.fixture(provider)
                        state = self.data[f'{name}.state.json']
                        rows = self.data[f'{name}.chats.json']['chats']
                        if defect == 'wrong-row':
                            if name in ('archived', 'after'):
                                next(row for row in rows if row['id'] == self.chat)['id'] = 'wrong-chat'
                            elif rows:
                                rows[0]['id'] = self.chat
                            else:
                                rows.append(dict(id=self.chat, provider=provider, archived=False))
                        elif defect == 'pending':
                            state['pending_archives'] = 1
                        elif defect == 'wrong-view':
                            state['show_archived'] = not state['show_archived']
                        else:
                            state['chat_count'] += 1
                        with self.assertRaises(AssertionError):
                            self.check()

    def test_wrong_target_provider_or_archive_flag_fails(self):
        for provider in ('telegram', 'signal'):
            for name in ('archived', 'after'):
                for field, value in [('provider', 'whatsapp'), ('archived', name != 'archived')]:
                    with self.subTest(provider=provider, name=name, field=field):
                        self.fixture(provider)
                        next(row for row in self.data[f'{name}.chats.json']['chats'] if row['id'] == self.chat)[field] = value
                        with self.assertRaises(AssertionError):
                            self.check()

    def test_missing_archive_capture_proof_or_shortcut_fails(self):
        for provider in ('telegram', 'signal'):
            for filename in ('archived.png', 'archived-inbox.state.json', 'unarchived-archive.chats.json', 'hub-proof.log', 'actions.log'):
                with self.subTest(provider=provider, filename=filename):
                    self.fixture(provider)
                    if filename in self.data:
                        self.data.pop(filename)
                        (self.folder / filename).unlink(missing_ok=True)
                    else:
                        (self.folder / filename).write_text('')
                    with self.assertRaises((AssertionError, FileNotFoundError)):
                        self.check()

    def test_journeys_pin_ctrl_e_and_local_archive_transitions(self):
        for provider in ('telegram', 'signal'):
            source = (ROOT / f'tools/verify-wazig/{provider}.ps1').read_text()
            self.assertEqual(source.count("Send-Keys $Session '^e'"), 2)
            for fragment in ["'Show archived chats'", "'Show inbox chats'", 'Save-Screen $Session archived-inbox',
                             'Save-Screen $Session archived', 'Save-Screen $Session unarchived-archive',
                             "Hub-Pass $Session local-archive-unarchive", "$_.method -eq 'POST'"]:
                self.assertIn(fragment, source)
            self.assertNotIn('archive-unsupported', source)
            self.assertNotIn('unsupported archive settled', source)


class InlineLinksChecksTests(unittest.TestCase):
    def test_block_row_is_scrolled_into_view_before_its_quote_is_read(self):
        text = (ROOT / 'tools/verify-wazig/journey-inline-links.ps1').read_text()
        read = text.index("$blockShown = Read-Control $session messages")
        press = text.rfind('[InlineLinksNative]::Press(0x22)', 0, read)
        self.assertGreater(press, text.index("'quote-outgoing'"))
        wait = text.index("'fixture fallback quote painted'")
        self.assertLess(wait, read)

    def test_reply_row_is_scrolled_back_into_view_after_the_block_row(self):
        text = (ROOT / 'tools/verify-wazig/journey-inline-links.ps1').read_text()
        ctrl_o = text.index("name='ctrl-o'")
        press = text.index('[InlineLinksNative]::Press(0x21)', ctrl_o)
        wait = text.index("'fixture reply painted again'", press)
        self.assertLess(wait, text.index("$reply = Get-InlineRow $session 'INLINE-REPLY'", ctrl_o))

    def test_scroll_steps_reclaim_the_app_before_pressing_again(self):
        text = (ROOT / 'tools/verify-wazig/journey-inline-links.ps1').read_text()
        for label, key in (("'fixture fallback quote painted'", '0x22'),
                           ("'fixture reply painted again'", '0x21')):
            with self.subTest(step=label):
                wait = text.index(label)
                start = text.rindex('Wait-Until {', 0, wait)
                block = text[start:wait]
                press = block.index(f'[InlineLinksNative]::Press({key})')
                self.assertIn('Focus-InlineApp $session', block[:press])
                before_wait = text[:start].rsplit('\n', 2)
                self.assertTrue(any(f'[InlineLinksNative]::Press({key})' in line for line in before_wait),
                                f'{label} must press before it waits')

    def test_a_launched_url_releases_the_foreground_before_the_next_step(self):
        journey = (ROOT / 'tools/verify-wazig/journey-inline-links.ps1').read_text()
        click = journey.split('function Invoke-InlineClick', 1)[1].split('function Get-InlineRow', 1)[0]
        receipt = click.index('Wait-InlineReceipt $Session ($receiptsBefore + 1) $Url')
        dismiss = click.index('Clear-InlineLauncher $Session', receipt)
        self.assertLess(dismiss, click.index('Focus-InlineApp $Session', dismiss))

    def test_foreground_launcher_dismissal_leaves_the_app_and_shell_alone(self):
        native = (ROOT / 'tools/verify-wazig/inline-links-native.cs').read_text()
        helper = native.split('public static string DismissForegroundLauncher(int pid, long appStartTicks)', 1)[1].split('\n    }', 1)[0]
        self.assertIn('GetForegroundWindow', helper)
        self.assertIn('PostMessageW', helper)
        self.assertIn('0x0010', helper)
        self.assertIn('VirtualKeyEscape', helper)
        self.assertIn('const ushort VirtualKeyEscape = 0x1B;', native)
        self.assertIn('Array.IndexOf(ShellWindows, cls) >= 0', helper)
        shell_classes = native.split('string[] ShellWindows = {', 1)[1].split('};', 1)[0]
        for window_class in ('Progman', 'WorkerW', 'Shell_TrayWnd', 'Shell_SecondaryTrayWnd'):
            self.assertIn(f'"{window_class}"', shell_classes)
        self.assertIn('owner == pid', helper)
        self.assertIn('ProcessStartTicks(owner) > appStartTicks', helper)
        self.assertIn('Clear-InlineLauncher $Session', (ROOT / 'tools/verify-wazig/journey-inline-links.ps1').read_text())
        self.assertIn('[long]$Session.startTicks', (ROOT / 'tools/verify-wazig/journey-inline-links.ps1').read_text())

    def test_slack_reads_the_visible_fallback_quote_because_thread_replies_are_hidden(self):
        text = (ROOT / 'tools/verify-wazig/journey-inline-links.ps1').read_text()
        self.assertIn("$quoteRowId = if ($case.provider -ceq 'slack') { 'INLINE-BLOCK' } else { 'INLINE-REPLY' }", text)
        self.assertIn('Where-Object id -CEQ $quoteRowId', text)
        self.assertIn("$targets[$case.provider][$quoteTargetKey]", text)
        self.assertNotIn("\"$($case.provider)-incoming\" $quoteUrl", text)

    def test_evidence_checker_reads_the_same_visible_slack_row_as_the_journey(self):
        text = (ROOT / 'tools/verify-wazig/check-inline-links-evidence.py').read_text()
        self.assertIn("threaded = provider == 'slack'", text)
        self.assertIn("rows['INLINE-BLOCK' if threaded else 'INLINE-REPLY']", text)
        self.assertIn("target['fallback' if threaded else 'quote']", text)
        self.assertIn("assert threaded or reply['quoted_msg_id'] == 'INLINE-BODY'", text)
        self.assertIn("by_name['quote-fallback']['messages']['messages']", text)
        self.assertIn("['fallback' if provider == 'slack' else 'quote'] for provider in providers", text)
        journey = (ROOT / 'tools/verify-wazig/journey-inline-links.ps1').read_text()
        self.assertIn("$fallbackClick['messages'] = $blockShown", journey)

    def test_link_rectangles_are_asserted_before_they_are_indexed(self):
        text = (ROOT / 'tools/verify-wazig/journey-inline-links.ps1').read_text()
        guard = text.index("'Body link rectangles missing'")
        index = text.index('$bodyRects = @($body.link_rects[0]')
        self.assertLess(guard, index)

    def test_fixture_keeps_a_wrapped_body_url_after_the_preview_url(self):
        tools = ROOT / 'tools/verify-wazig'
        namespace = runpy.run_path(str(tools / 'fake-hub.py'))
        handler_type = runpy.run_path(str(tools / 'inline-links-fixture.py'),
                                     init_globals=namespace)['InlineLinksHandler']
        handler = object.__new__(handler_type)
        handler.server = unittest.mock.Mock(server_port=1234)
        handler.authorized = unittest.mock.Mock(return_value=True)
        handler.stamp = unittest.mock.Mock(return_value='2026-01-01T00:00:00Z')
        handler.respond = unittest.mock.Mock()
        for chat, _, provider, _ in handler.chats:
            with self.subTest(provider=provider):
                handler.path = '/v1/wazig/messages?chat=' + chat
                handler.do_GET()
                status, rows = handler.respond.call_args.args
                self.assertEqual(status, 200)
                body = next(row for row in rows if row['MsgID'] == 'INLINE-BODY')
                prefix = 'http://127.0.0.1:1234/inline-links/' + provider
                self.assertTrue(body['Text'].startswith('Synthetic text '))
                self.assertEqual(re.findall(r'http://\S+', body['Text']),
                                 [prefix + '-preview', prefix + '-body-' + 'abcdefghij' * 18])

    def test_journey_accepts_search_and_positions_body_before_reading_rects(self):
        source = (ROOT / 'tools/verify-wazig/journey-inline-links.ps1').read_text()
        case = source.split('foreach ($case in $cases) {', 1)[1]
        steps = [
            '"fixture $($case.provider) loaded"',
            '[InlineLinksNative]::Press(0x0D)',
            "ClassNameProperty, 'MessagesPalette'",
            '$palettes.Count -eq 0',
            "'inline chat search closed'",
            '[InlineLinksNative]::Press(0x21)',
            '$body.bubble[1] -ge 72',
            '$body.link_rects.Count -gt 0',
            '"fixture $($case.provider) painted"',
            "Record-InlineStage $session @{ name=\"$($case.provider)-fixture\"; messages=$shown }",
        ]
        position = 0
        for step in steps:
            found = case.find(step, position)
            self.assertNotEqual(found, -1, f'Missing or out-of-order inline journey step: {step}')
            position = found + len(step)


class ChatListAlignmentTests(unittest.TestCase):
    def test_hanging_indent_evidence_rejects_old_layout_and_weight(self):
        check = runpy.run_path(str(ROOT / 'tools/verify-wazig/evidence-chat-lists.py'), run_name='alignment_test')['check_alignment']
        items = [dict(marker_x=10 + depth, text_x=20 + depth, ink_x=21 + depth,
                      continuations=[dict(x=20 + depth, ink_x=21 + depth, y=30)])
                 for depth in [0, 0, 0, 0, 0, 0, 4, 8]]
        checks = [dict(stage=stage, body_weight=400, font_height=height, items=copy.deepcopy(items))
                  for stage, height in [('baseline', -14), ('larger', -16)]]
        check(checks)
        for mutation in ['weight', 'left-edge', 'marker-edge', 'pixels', 'nesting', 'missing-wrap']:
            broken = copy.deepcopy(checks)
            row = broken[0]
            if mutation == 'weight':
                row['body_weight'] = 500
            elif mutation == 'left-edge':
                row['items'][0]['continuations'][0]['x'] = 0
            elif mutation == 'marker-edge':
                row['items'][0]['continuations'][0]['x'] = row['items'][0]['marker_x']
            elif mutation == 'pixels':
                row['items'][0]['continuations'][0]['ink_x'] -= 5
            elif mutation == 'nesting':
                row['items'][6]['text_x'] = row['items'][5]['text_x']
            else:
                row['items'][0]['continuations'] = []
            with self.subTest(mutation=mutation), self.assertRaises(AssertionError):
                check(broken)



class AttachmentPickerTests(unittest.TestCase):
    def test_owned_attachment_picker_ignores_unavailable_global_focus(self):
        source = (ROOT / 'tools/verify-wazig/harness.ps1').read_text()
        helper = re.search(r'function Get-AttachmentPicker\(\$Session\) \{[\s\S]*?\n\}', source)
        self.assertIsNotNone(helper, 'Attachment selection must use process-owned native dialogs')
        for feature in ('telegram', 'signal'):
            journey = (ROOT / f'tools/verify-wazig/{feature}.ps1').read_text()
            self.assertRegex(journey, r"\$picker = Wait-Until \{\s+Get-AttachmentPicker \$Session\s+\} 'owned attachment picker'")
            self.assertNotIn('AutomationElement]::FromHandle([VerifyWindow]::GetForegroundWindow())', journey)
            for required in ('Attachment WM_SETTEXT failed', 'Attachment filename was not set', 'Attachment BM_CLICK timed out'):
                self.assertIn(required, journey)
        if not shutil.which('pwsh'):
            self.skipTest('PowerShell runtime is exercised by GitHub CI')
        fixture = r"""
$ErrorActionPreference = 'Stop'
Add-Type @'
using System;
namespace Windows.Automation {
    public enum TreeScope { Children, Descendants }
    public class AutomationElement {
        public static string ProcessIdProperty = "process";
        public static string ClassNameProperty = "class";
    }
    public class PropertyCondition {
        public string Property;
        public object Value;
        public PropertyCondition(string property, object value) { Property = property; Value = value; }
    }
    public class AndCondition {
        public PropertyCondition[] Rules;
        public AndCondition(PropertyCondition first, PropertyCondition second) { Rules = new[] { first, second }; }
    }
}
public class VerifyWindow {
    public static IntPtr GetForegroundWindow() { throw new InvalidOperationException("Global focus is unavailable"); }
    public static IntPtr FindWindowEx(IntPtr parent, IntPtr after, string name, string title) { return IntPtr.Zero; }
}
public class FixtureElement {
    public FixtureElement Current { get { return this; } }
    public int ProcessId;
    public string ClassName;
    public int NativeWindowHandle;
    public FixtureElement(int pid, string name, int handle) { ProcessId = pid; ClassName = name; NativeWindowHandle = handle; }
}
public class FixtureRoot {
    public static bool ZeroHandle;
    public FixtureElement FindFirst(Windows.Automation.TreeScope scope, Windows.Automation.AndCondition condition) {
        if (scope != Windows.Automation.TreeScope.Descendants) throw new InvalidOperationException("Dialog belongs beneath the verified app");
        foreach (var item in new[] { new FixtureElement(99, "#32770", 1), new FixtureElement(42, "OtherWindow", 2), new FixtureElement(42, "#32770", ZeroHandle ? 0 : 3) }) {
            bool matches = true;
            foreach (var rule in condition.Rules) {
                object value = rule.Property == "process" ? (object)item.ProcessId : item.ClassName;
                if (!Object.Equals(rule.Value, value)) matches = false;
            }
            if (matches) return item;
        }
        return null;
    }
}
'@
function Get-Window($Session) {
    if ($null -eq $Session) { throw 'Missing verified session' }
    return [FixtureRoot]::new()
}
"""
        assertions = r"""
$found = Get-AttachmentPicker @{ pid = 42 }
if ($null -eq $found -or $found.ToInt64() -ne 3) { throw 'Did not select the owned dialog in the application tree' }
$missing = Get-AttachmentPicker @{ pid = 43 }
if ($null -ne $missing) { throw 'Accepted a dialog from another process' }
if ($missing) { throw 'Missing dialog prematurely completed the wait' }
[FixtureRoot]::ZeroHandle = $true
$zero = Get-AttachmentPicker @{ pid = 42 }
if ($null -ne $zero) { throw 'Zero handle prematurely completed the wait' }
Write-Output 'OWNED_PICKER_OK'
"""
        desktop_child_lookup = r"""
function Get-AttachmentPicker($Session) {
    $dialog = [VerifyWindow]::FindWindowEx([IntPtr]::Zero, [IntPtr]::Zero, '#32770', $null)
    if ($dialog -ne [IntPtr]::Zero) { return $dialog }
    return $null
}
"""
        broken = subprocess.run(['pwsh', '-NoProfile', '-NonInteractive', '-Command', fixture + desktop_child_lookup + assertions], capture_output=True, text=True)
        self.assertNotEqual(broken.returncode, 0, broken.stdout + broken.stderr)
        self.assertIn('Did not select the owned dialog', broken.stderr)
        self.assertNotIn('OWNED_PICKER_OK', broken.stdout)
        result = subprocess.run(['pwsh', '-NoProfile', '-NonInteractive', '-Command', fixture + helper.group() + assertions], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('OWNED_PICKER_OK', result.stdout)
        print('OWNED_PICKER_RUNTIME_OK')



class FontEditGeometryTests(unittest.TestCase):
    def test_screen_rect_uses_each_native_coordinate(self):
        source = (ROOT / 'tools/verify-wazig/journey-appearance.ps1').read_text()
        rect = re.search(r'function Font-Rect\(\$Rect\) \{[^\n]+\}', source)
        helper = re.search(r'function Font-EditGeometry\(\$Edit, \$Pattern\) \{[\s\S]*?\n\}', source)
        self.assertIsNotNone(rect)
        self.assertIsNotNone(helper)
        if not shutil.which('pwsh'):
            self.skipTest('PowerShell runtime is exercised by hosted CI')
        fixture = r"""
$ErrorActionPreference = 'Stop'
Add-Type @'
using System;
public static class LayoutCapture {
    public struct Rect { public int Left, Top, Right, Bottom; }
    public static Rect GetRect(IntPtr handle, uint message, uint index) {
        if (handle != (IntPtr)17 || message != 0xB2 || index != 0) throw new Exception("Wrong native request");
        return new Rect { Left = 2, Top = 8, Right = 102, Bottom = 42 };
    }
}
public static class VerifyWindow {
    public struct Point { public int X, Y; }
    public static bool ClientToScreen(IntPtr handle, ref Point point) {
        if (handle != (IntPtr)17) return false;
        point.X = 300; point.Y = 200; return true;
    }
}
'@
function Assert-That($Condition, [string]$Message) { if (-not $Condition) { throw $Message } }
$edit = @{ Current = @{ NativeWindowHandle = 17 } }
$range = [pscustomobject]@{}
$range | Add-Member -MemberType ScriptMethod -Name GetBoundingRectangles -Value {
    return @([pscustomobject]@{ Left = 303; Top = 209; Right = 390; Bottom = 230; Width = 87; Height = 21 })
}
$pattern = @{ DocumentRange = $range }
"""
        assertions = r"""
$geometry = Font-EditGeometry $edit $pattern
if (($geometry.formatting -join ',') -cne '302,208,402,242') { throw 'Wrong formatting coordinates' }
if (($geometry.line -join ',') -cne '303,209,390,230') { throw 'Wrong UIA line coordinates' }
Write-Output 'FONT_GEOMETRY_OK'
"""
        broken = helper.group().replace(
            '@(($format.Left + $origin.X), ($format.Top + $origin.Y), ($format.Right + $origin.X), ($format.Bottom + $origin.Y))',
            '@($format.Left + $origin.X, $format.Top + $origin.Y, $format.Right + $origin.X, $format.Bottom + $origin.Y)')
        self.assertNotEqual(broken, helper.group(), 'The historical arithmetic regression must be reproducible')
        command = ['pwsh', '-NoProfile', '-NonInteractive', '-Command']
        rejected = subprocess.run(command + [fixture + rect.group() + '\n' + broken + assertions], capture_output=True, text=True)
        self.assertNotEqual(rejected.returncode, 0, rejected.stdout + rejected.stderr)
        result = subprocess.run(command + [fixture + rect.group() + '\n' + helper.group() + assertions], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('FONT_GEOMETRY_OK', result.stdout)


class SidebarSurfaceTests(unittest.TestCase):
    def setUp(self):
        self.checker = runpy.run_path(str(ROOT / 'tools/verify-wazig/check-sidebar-surface.py'))
        self.layout = dict(client=[0, 23, 1024, 720], edge=300, dpi=96,
                           canvas=[301, 23, 723, 631])
        self.messages = [dict(id='ISSUE-462-PARAGRAPH', bubble=[14, 505, 554, 617])]
        self.image = [[(24, 24, 24)] * 300 + [(46, 46, 46)] + [(16, 16, 16)] * 723
                      for _ in range(720)]
        self.image[94][66:74] = [(242, 242, 242)] * 8
        for y in range(528, 640):
            colour = 36 - (y - 528) * 4 // 111
            self.image[y][315:855] = [(colour, colour, colour)] * 540

    def measure(self):
        return self.checker['measure_design'](self.image, self.layout, self.messages)

    def test_empty_chat_subtitle_does_not_require_kind_text(self):
        metrics = self.measure()
        self.checker['validate_design'](metrics)
        self.assertEqual(set(metrics['text']), {'name'})
        self.assertEqual(metrics['text']['name']['pixels'], 8)
        self.assertEqual(metrics['text']['name']['rgb'], [242, 242, 242])

    def test_missing_chat_name_is_still_rejected(self):
        self.image[94][66:74] = [(24, 24, 24)] * 8
        with self.assertRaisesRegex(AssertionError, 'missing list text'):
            self.measure()

    def test_wrong_chat_name_colour_is_still_rejected(self):
        self.image[94][66:74] = [(138, 138, 138)] * 8
        with self.assertRaises(AssertionError):
            self.checker['validate_design'](self.measure())


class AppearanceVersionTests(unittest.TestCase):
    def fixture(self, folder, version):
        session = dict(feature='appearance', sha256='fixture-binary', commit='fixture-commit',
                       expected_version=version, expected_product='Postbox', pid=2, startTicks='new', id='fixture-id', root='fixture-root')
        state = dict(version=version, chat_count=3, pending_sends=0, pending_archives=0,
                     sync='stopped', search='', theme='amoled', production_preferences_absent=True,
                     whatsapp_store_absent=True, telegram_store_absent=True)
        files = {'session.json': session, 'side-effects.json': state,
                 'text-scale.json': dict(initial_saved=False, larger=110, reset=100,
                                        baseline_points=10, larger_points=12, reset_points=10)}
        files['font-viewport.json'] = dict(width=1920, height=1032, hosted_only=True)
        files['font-palette.json'] = dict(edit_height=36, row_height=44, body_line_height=20, small_line_height=20, item=[0, 0, 300, 44], group_draw=dict(scale=150, renderer='directwrite', item=[0, 0, 300, 44], draw=[200, 2, 290, 22], text_top=3, text_bottom=20), draw=dict(scale=150, renderer='directwrite', item=[0, 0, 300, 44], draw=[10, 0, 200, 44], text_top=10, text_bottom=30))
        (folder / 'text-preset-palette.png').write_bytes(b'\x89PNG\r\n\x1a\n' + b'x' * 11000)
        files['text-presets.json'] = [dict(scale=scale, points=scale / 10, chat_font_height=-scale,
                                            list_font_height=-scale, list_uia_height=200, composer_uia_height=50,
                                            composer=dict(formatting=[10, 10, 300, 40], line=[12, 12, 200, 35]),
                                            list_item=[0, 0, 300, 56],
                                            list_draw=dict(scale=scale, renderer='directwrite', item=[0, 0, 300, 56], draw=[66, 4, 250, 28], text_top=6, text_bottom=26),
                                            preview_draw=dict(scale=scale, renderer='gdi', item=[0, 0, 300, 56], draw=[66, 28, 250, 52], text_top=29, text_bottom=50),
                                            chat=dict(id='GROUP-OWN', bubble=[10, 10, 200, 70], words=[dict(rect=[20, 20, 80, 40])]),
                                            list=dict(scale=scale, row_height=56, body_line_height=20,
                                                      name_top=4, preview_top=28, preview_bottom=52,
                                                      name_line_height=20, time_line_height=18, preview_line_height=20))
                                      for scale in (80, 100, 125, 150)]
        files['font-restart.json'] = dict(old_pid=1, old_start='old', new_pid=2, new_start='new',
                                          id='fixture-id', root='fixture-root', sha256='fixture-binary')
        files['text-preset-restart.state.json'] = dict(version=version, font_layout=dict(scale=150))
        files['text-fresh-default.state.json'] = dict(version=version, font_layout=dict(scale=100))
        (folder / 'text-fresh-default.png').write_bytes(b'\x89PNG\r\n\x1a\n' + b'x' * 11000)
        for size in (80, 100, 125, 150):
            (folder / f'text-preset-{size}.png').write_bytes(b'\x89PNG\r\n\x1a\n' + str(size).encode() * 11000)
        (folder / 'text-preset-restart.png').write_bytes(b'\x89PNG\r\n\x1a\n' + b'x' * 11000)
        files['shared-design.json'] = dict(width=1920, height=1032, draft='Shared design check',
                                           foreground_pixels=100, raised_pixels=3000,
                                           pill=dict(width=116, height=32))
        files['dictation-transcript.json'] = dict(expected='Shared design check Go forward ten meters.',
                                                  actual='Shared design check Go forward ten meters.')
        for name in ('before', 'action', 'text-larger', 'after', 'group-senders'):
            files[name + '.state.json'] = state
            (folder / (name + '.png')).write_bytes(b'\x89PNG\r\n\x1a\n' + name.encode() * 11000)
            (folder / (name + '.uia.txt')).write_text(f'MessagesZig | Combined inbox - Postbox v{version}\n')
        for name, value in files.items():
            (folder / name).write_text(json.dumps(value))
        (folder / 'group-layout.txt').write_text('GROUP_LAYOUT_OK: fixture')
        (folder / 'group-senders.messages.json').write_text(json.dumps(dict(messages=[dict(id=name) for name in ('GROUP-FIRST', 'GROUP-SAME', 'GROUP-DAY', 'GROUP-OTHER', 'GROUP-QUOTE', 'GROUP-OWN')])))
        (folder / 'result.txt').write_text('JOURNEY PASSED: appearance')
        (folder / 'cleanup.txt').write_text('CLEANUP PASSED: fixture removed')
        (folder / 'preferences.txt').write_text('FontScale 100')
        keys = ('^k', 'Theme: Graphite', 'Make text larger', 'Text size: Small', 'Text size: Default', 'Text size: Large', 'Text size: Larger', 'Quit Postbox', '{ENTER}', '^0')
        (folder / 'actions.log').write_text('\n'.join('keys: ' + key for key in keys))

    def run_oracle(self, folder, source=None):
        script = ROOT / 'tools/verify-wazig/evidence-palette.py'
        if source is not None:
            script = folder / 'historical-validator.py'
            script.write_text(source)
        return subprocess.run([sys.executable, str(script), str(folder)], capture_output=True, text=True)

    def test_published_version_passes_and_historical_fixed_version_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            self.fixture(folder, '1.2.345')
            result = self.run_oracle(folder)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            old = subprocess.check_output(['git', 'show', '2653484:tools/verify-wazig/evidence-palette.py'], cwd=ROOT, text=True)
            self.assertNotEqual(self.run_oracle(folder, old).returncode, 0)

    def test_actual_dictation_transcript_is_required(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            self.fixture(folder, '1.2.345')
            (folder / 'run.log').write_text('')
            self.assertEqual(self.run_oracle(folder).returncode, 0)
            (folder / 'dictation-transcript.json').write_text(json.dumps(dict(
                expected='Shared design check Go forward ten meters.', actual='Shared design check')))
            (folder / 'run.log').write_text('recorded PCM reaches the production composer')
            self.assertNotEqual(self.run_oracle(folder).returncode, 0)

    def test_clipped_preset_and_wrong_restart_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            self.fixture(folder, '1.2.345')
            presets = json.loads((folder / 'text-presets.json').read_text())
            presets[-1]['list']['name_line_height'] = 30
            (folder / 'text-presets.json').write_text(json.dumps(presets))
            self.assertNotEqual(self.run_oracle(folder).returncode, 0)
            self.fixture(folder, '1.2.345')
            restart = json.loads((folder / 'font-restart.json').read_text())
            restart['sha256'] = 'different-binary'
            (folder / 'font-restart.json').write_text(json.dumps(restart))
            self.assertNotEqual(self.run_oracle(folder).returncode, 0)

    def test_rendered_overflow_and_missing_measurements_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            self.fixture(folder, '1.2.345')
            cases = [
                ('text-presets.json', lambda rows: rows[-1]['composer'].update(formatting=[10, 10, 300, 25])),
                ('text-presets.json', lambda rows: rows[-1]['list_draw'].update(text_bottom=29)),
                ('text-presets.json', lambda rows: rows[-1]['preview_draw'].update(text_bottom=53)),
                ('text-presets.json', lambda rows: rows[-1]['chat']['words'][0].update(rect=[20, 20, 201, 40])),
                ('text-presets.json', lambda rows: rows[-1].pop('chat')),
                ('text-presets.json', lambda rows: rows[-1].pop('list_draw')),
                ('font-palette.json', lambda row: row['draw'].update(text_bottom=45)),
                ('font-palette.json', lambda row: row['group_draw'].update(text_bottom=23)),
                ('font-palette.json', lambda row: row.pop('draw')),
            ]
            for filename, mutate in cases:
                path = folder / filename
                original = path.read_text()
                data = json.loads(original)
                mutate(data)
                path.write_text(json.dumps(data))
                with self.subTest(filename=filename, mutation=str(mutate)):
                    self.assertNotEqual(self.run_oracle(folder).returncode, 0)
                path.write_text(original)

    def test_wrong_installed_version_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            self.fixture(folder, '0.0.526')
            session = json.loads((folder / 'session.json').read_text())
            session['expected_version'] = '1.2.345'
            (folder / 'session.json').write_text(json.dumps(session))
            self.assertNotEqual(self.run_oracle(folder).returncode, 0)


class CleanupReuseTests(unittest.TestCase):
    def test_cleanup_script_tolerates_a_second_pass_and_a_reused_bridge_pid(self):
        script = (Path(__file__).resolve().parents[1] / 'tools/verify-wazig/cleanup.ps1').read_text()
        self.assertIn("'^CLEANUP PASSED:'", script)
        self.assertIn('CLEANUP ALREADY PASSED', script)
        self.assertIn("$done = Join-Path $Evidence 'cleanup.txt'", script)
        self.assertIn("Set-Content (Join-Path $session.evidence 'bridge-pid-reused.json')", script)
        self.assertNotIn("'Fake bridge PID was reused'", script)
        self.assertNotIn("'Fake bridge PID reused'", script)
        self.assertLess(script.index('if ($owned) {'), script.index('foreach ($assertion in $assertions)'))
        self.assertEqual(script.count('foreach ($assertion in $assertions)'), 1)


if __name__ == '__main__':
    unittest.main()
