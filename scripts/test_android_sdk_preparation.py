"""Exercise the SDK failure that broke CI without downloading Android tools."""
import configparser
from pathlib import Path
import subprocess
import tempfile
import unittest

from prepare_android_sdk import prepare


class AndroidSdkPreparationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='xphos_sdk_test_')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.sdk = self.root/'sdk'
        manager = self.sdk/'tools/bin/sdkmanager'
        manager.parent.mkdir(parents=True)
        manager.touch()
        self.spec = self.root/'buildozer.spec'
        self.original = ('[app]\nandroid.sdk_path = %(source.dir)s/sdk\n'
                         'android.api = 35\nandroid.minapi = 31\nandroid.ndk_api = 31\n'
                         'android.ndk_path = /verified/r28c\np4a.commit = qt-pinned\n'
                         '[other]\nandroid.skip_update = False\n')
        self.spec.write_text(self.original, encoding='utf-8')

    def complete_sdk(self, version='37.0.0'):
        for relative in (f'build-tools/{version}/aidl', f'build-tools/{version}/aapt2',
                         f'build-tools/{version}/apksigner', 'platform-tools/adb',
                         'platforms/android-35/android.jar'):
            path = self.sdk/relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()

    def test_stable_install_is_explicit_and_skip_only_follows_full_verification(self):
        commands = []
        def install(command, **kwargs):
            commands.append((command, kwargs))
            self.assertEqual(self.spec.read_text(encoding='utf-8'), self.original)
            self.complete_sdk()
        prepare(self.spec, '37.0.0', run=install)
        command, options = commands[0]
        self.assertEqual(command[1:], [f'--sdk_root={self.sdk}', '--channel=0', '--install',
            'platform-tools', 'build-tools;37.0.0', 'platforms;android-35'])
        self.assertTrue(options['check'])
        self.assertTrue(options['input'].startswith('y\n'))
        config = configparser.ConfigParser(interpolation=None)
        config.read(self.spec, encoding='utf-8')
        self.assertTrue(config['app'].getboolean('android.skip_update'))
        self.assertFalse(config['other'].getboolean('android.skip_update'))
        self.assertEqual(config['app']['android.minapi'], '31')
        self.assertEqual(config['app']['android.ndk_api'], '31')
        self.assertEqual(config['app']['android.ndk_path'], '/verified/r28c')
        self.assertEqual(config['app']['p4a.commit'], 'qt-pinned')

    def test_preview_or_ambiguous_requested_versions_fail_without_install_or_spec_edit(self):
        for value in ('38.0.0rc1', '38.0.0-rc1', 'latest', '37', '37.0.0\n'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                prepare(self.spec, value, run=lambda *a, **k:self.fail('Unexpected SDK install'))
            self.assertEqual(self.spec.read_text(encoding='utf-8'), self.original)

    def test_failed_install_or_incomplete_sdk_cannot_disable_updates(self):
        def fail(*args, **kwargs):
            raise subprocess.CalledProcessError(1, args[0])
        with self.assertRaises(subprocess.CalledProcessError):
            prepare(self.spec, '37.0.0', run=fail)
        with self.assertRaisesRegex(ValueError, 'missing aidl'):
            prepare(self.spec, '37.0.0', run=lambda *a, **k:None)
        self.assertEqual(self.spec.read_text(encoding='utf-8'), self.original)

    def test_installed_preview_or_newer_toolchain_is_not_silently_used(self):
        self.complete_sdk()
        for value in ('38.0.0rc1', '38.0.0'):
            with self.subTest(value=value):
                extra = self.sdk/'build-tools'/value
                extra.mkdir()
                with self.assertRaises(ValueError):
                    prepare(self.spec, '37.0.0', run=lambda *a, **k:None)
                extra.rmdir()
                self.assertEqual(self.spec.read_text(encoding='utf-8'), self.original)

    def test_missing_generated_configuration_fails_before_sdk_commands(self):
        for text in ('[other]\nvalue=1\n', '[app]\nandroid.api=35\n',
                     '[app]\nandroid.sdk_path=sdk\nandroid.api=latest\n'):
            self.spec.write_text(text, encoding='utf-8')
            with self.assertRaises(ValueError):
                prepare(self.spec, '37.0.0', run=lambda *a, **k:self.fail('Unexpected SDK install'))


if __name__ == '__main__':
    unittest.main()
