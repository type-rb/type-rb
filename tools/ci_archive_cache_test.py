"""Host cache inputs, verified reuse and scheduled cold comparisons."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ci_archive_cache as cache
from network_artifacts import artifact_spec, identity, target_name, verify


class Inputs(unittest.TestCase):
    def test_incomplete_toolchain_disables_reuse(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(cache.key(), '')

    def test_input_changes_never_share_a_key(self):
        env = dict(ImageOS='image', ImageVersion='1', RUNNER_ARCH='ARM64', RUNNER_ENVIRONMENT='github-hosted')
        with patch.dict(os.environ, env, clear=True), patch.object(cache, 'command', return_value='tool'), \
                patch.object(cache.shutil, 'which', return_value='/tool'), \
                patch.object(cache, 'digest', return_value='first'), patch.object(cache, 'target_name', return_value='darwin-arm64'):
            key = cache.key()
            self.assertTrue(key)
            for name in (*env, 'SDKROOT', 'CPPFLAGS', 'CC', 'CMAKE_TOOLCHAIN_FILE'):
                with self.subTest(name=name), patch.dict(os.environ, {name: 'different'}):
                    self.assertNotEqual(cache.key(), key)
            for changed in cache.INPUTS:
                with self.subTest(path=changed), patch.object(cache, 'digest', side_effect=lambda path: 'second' if path == changed else 'first'):
                    self.assertNotEqual(cache.key(), key)
            for tool in ('cc', 'c++', 'xcrun', 'sw_vers', 'cmake'):
                with self.subTest(tool=tool), patch.object(cache, 'command', side_effect=lambda name, *_: 'other' if name == tool else 'tool'):
                    self.assertNotEqual(cache.key(), key)
            with patch.object(cache, 'command', side_effect=OSError):
                self.assertEqual(cache.key(), '')

    def test_job_only_enables_exact_pr_hits_and_saves_main_pushes(self):
        workflow = (cache.TOOLS.parent / '.github/actions/ci-network/action.yml').read_text()
        self.assertNotIn('restore-keys:', workflow)
        enable = next(line for line in workflow.splitlines() if 'TRBN_PR_ARCHIVE_KEY:' in line)
        self.assertIn("github.event_name == 'pull_request' && steps.archives.outcome == 'success'", enable)
        self.assertIn("steps.archives.outputs.cache-hit == 'true' && steps.inputs_key.outputs.key", enable)
        save = workflow.split('uses: actions/cache/save@')[0].rsplit('    - name:', 1)[1]
        self.assertIn("github.event_name == 'push' && github.ref == 'refs/heads/main' && steps.stage.outcome == 'success'", save)
        self.assertIn("github.event_name == 'schedule'", workflow)


class Reuse(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.root = self.temp / 'qualified-static'
        for control in (
                patch.dict(os.environ, RUNNER_TEMP=temp.name, GITHUB_EVENT_NAME='pull_request',
                           GITHUB_REF='refs/heads/main', TRBN_PR_ARCHIVE_KEY='exact'),
                patch.object(cache, 'key', return_value='exact'),
                patch.object(cache, 'command', return_value='compiler')):
            control.start()
            self.addCleanup(control.stop)
        for family in cache.FAMILIES:
            self.fixture(family)
        cache.finish(self.temp, 'exact', 'push')

    def fixture(self, family, payload=b'original'):
        dest = self.temp / family
        dest.mkdir(exist_ok=True)
        pins, files, marker, libs = artifact_spec(family)
        config = {}
        if family == 'oidc':
            crypto = verify(self.temp / 'crypto', target_name(), 'crypto')
            config = dict(crypto_configuration=crypto['configuration'], crypto_libraries=crypto['libraries'])
        record = dict(schema=2, target=target_name(), linkage='static', pins=json.loads(pins.read_text()),
                      configuration=config, cc='compiler', cmake='cmake',
                      builder_sha256=cache.digest(cache.TOOLS / f'build-{family}-dependencies.py'),
                      artifact_tool_sha256=cache.digest(cache.TOOLS / 'network_artifacts.py'))
        obj = family + '-identity.o'
        for name in files - {obj}:
            (dest / name).write_bytes(payload)
        record['libraries'] = {lib: cache.digest(dest / (lib + '.a')) for lib in libs}
        (dest / obj).write_bytes(marker + json.dumps(identity(record)).encode() + b'\0')
        record['files'] = {n: dict(bytes=(dest / n).stat().st_size, sha256=cache.digest(dest / n)) for n in files}
        (dest / (family + '-build.json')).write_text(json.dumps(record))

    def test_all_families_require_verified_inputs(self):
        for family in cache.FAMILIES:
            self.assertEqual(cache.candidate(family, verify(self.temp / 'crypto', target_name(), 'crypto')),
                             self.root / family)
        self.assertIsNone(cache.candidate('oidc', dict(libraries={}, configuration={})))

    def test_partial_hit_and_wrong_key(self):
        for key in ('', 'partial'):
            with patch.dict(os.environ, TRBN_PR_ARCHIVE_KEY=key):
                self.assertIsNone(cache.candidate('crypto'))
        (self.root / 'inputs.json').write_text('{}')
        self.assertIsNone(cache.candidate('crypto'))

    def test_no_reuse_in_other_events(self):
        for event in ('push', 'schedule', 'release', 'workflow_dispatch', 'pull_request_target'):
            with patch.dict(os.environ, GITHUB_EVENT_NAME=event):
                self.assertIsNone(cache.candidate('crypto'))
        with self.assertRaises(ValueError):
            cache.finish(self.temp, 'exact', 'pull_request')
        with patch.dict(os.environ, GITHUB_REF='refs/pull/1/merge'), self.assertRaises(ValueError):
            cache.finish(self.temp, 'exact', 'push')

    def test_invalid_receipt_or_file_disables_the_bundle(self):
        record = self.root / 'oidc/oidc-build.json'
        original = record.read_bytes()
        for data in (b'{', b'null', original + b' '):
            record.write_bytes(data)
            self.assertIsNone(cache.candidate('sqlite'))
        record.write_bytes(original)
        library = self.root / 'compression/libdeflate.a'
        library.write_bytes(b'corrupt!')
        self.assertIsNone(cache.candidate('crypto'))
        library.unlink()
        self.assertIsNone(cache.candidate('crypto'))
        library.symlink_to(self.temp / 'compression/libdeflate.a')
        self.assertIsNone(cache.candidate('crypto'))

    def test_scheduled_comparison_requires_identical_outputs(self):
        cache.finish(self.temp, 'exact', 'schedule')
        self.fixture('sqlite', b'different')
        with self.assertRaisesRegex(ValueError, 'cold build differs'):
            cache.finish(self.temp, 'exact', 'schedule')

    def test_different_compiler_or_builder_disables_the_bundle(self):
        with patch.object(cache, 'command', return_value='other'):
            self.assertIsNone(cache.candidate('crypto'))
        digest = cache.digest
        with patch.object(cache, 'digest', side_effect=lambda path: 'other' if path.name == 'build-crypto-dependencies.py' else digest(path)):
            self.assertIsNone(cache.candidate('crypto'))


if __name__ == '__main__':
    unittest.main()
