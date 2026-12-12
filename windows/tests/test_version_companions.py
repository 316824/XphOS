"""Permanent artwork assignments use disposable stores, never user data."""
from contextlib import closing
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import version_companions as companions


def release(tag, identifier=None):
    value = {'tag_name': tag, 'html_url': 'https://github.com/316824/XphOS/releases/tag/'+tag}
    if identifier is not None:
        value['id'] = identifier
    return value


class VersionCompanionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='xphos-version-art-test-')
        self.root = Path(self.temporary.name)
        self.choose = Mock(side_effect=['butter', 'mint', 'calico', 'butter', 'mint'])
        self.store = companions.CompanionStore(self.root, chooser=self.choose)

    def tearDown(self):
        self.store.close()
        self.temporary.cleanup()

    def rows(self):
        with closing(sqlite3.connect(self.store.db_path)) as connection:
            return connection.execute('SELECT release_id,companion FROM companion_assignments ORDER BY id').fetchall()

    def execute(self, statement, values=()):
        with closing(sqlite3.connect(self.store.db_path)) as connection, connection:
            connection.execute(statement, values)

    def test_reopen_order_changes_and_new_releases_never_reroll_previous(self):
        releases = [release('v1.3', 13), release('v1.4', 14), release('v1.5', 15)]
        self.assertEqual(self.store.assign_many(releases), ('butter', 'mint', 'calico'))
        forbidden = Mock(side_effect=AssertionError('An old mapping must never be randomized again'))
        reopened = companions.CompanionStore(self.root, chooser=forbidden)
        self.assertEqual(reopened.assign_many(reversed(releases)), ('calico', 'mint', 'butter'))
        forbidden.assert_not_called()
        self.assertEqual(self.store.companion_for(release('v1.6', 16)), 'butter')
        self.assertEqual(self.store.assign_many(releases), ('butter', 'mint', 'calico'))
        self.assertEqual(self.choose.call_count, 4)

    def test_lookup_missing_store_does_not_create_directory_or_randomize(self):
        missing = self.root/'missing-parent'/'state'
        store = companions.CompanionStore(missing, chooser=self.choose)
        self.assertIsNone(store.lookup(release('v1.5', 155)))
        self.assertFalse(missing.exists())
        self.choose.assert_not_called()

    def test_lookup_known_id_or_tag_does_not_create_aliases(self):
        self.store.companion_for(release('v1.5', 155))
        before = self.store.db_path.read_bytes()
        self.assertEqual(self.store.lookup(release('renamed-v1.5', 155)), 'butter')
        self.assertEqual(self.store.lookup(release('v1.5')), 'butter')
        self.assertIsNone(self.store.lookup(release('new', 999)))
        self.assertEqual(self.store.db_path.read_bytes(), before)
        with closing(sqlite3.connect(self.store.db_path)) as connection:
            tags = connection.execute('SELECT tag FROM companion_tags').fetchall()
        self.assertEqual(tags, [('v1.5',)])
        self.choose.assert_called_once()

    def test_lookup_tag_before_id_returns_old_picture_without_binding_id(self):
        self.store.companion_for(release('v1.5'))
        self.assertEqual(self.store.lookup(release('v1.5', 155)), 'butter')
        self.assertEqual(self.rows(), [(None, 'butter')])
        self.assertEqual(self.store.companion_for(release('v1.5', 155)), 'butter')
        self.assertEqual(self.rows(), [(155, 'butter')])

    def test_lookup_conflict_and_corruption_are_reported_without_changes(self):
        self.store.companion_for(release('v1.5', 155))
        with self.assertRaises(companions.CompanionStoreError):
            self.store.lookup(release('v1.5', 156))
        self.store.db_path.write_bytes(b'corrupt-database')
        with self.assertRaises(companions.CompanionStoreError):
            self.store.lookup(release('v1.5', 155))
        self.assertEqual(self.store.db_path.read_bytes(), b'corrupt-database')
        self.choose.assert_called_once()

    def test_readonly_lookup_handles_unicode_and_space_in_user_data_path(self):
        store = companions.CompanionStore(self.root/'猫娘 对应#1', chooser=lambda _: 'calico')
        store.companion_for(release('v1.5', 155))
        self.assertEqual(store.lookup(release('v1.5', 155)), 'calico')

    def test_raw_github_release_prefers_public_page_over_api_url(self):
        value = {**release('v1.5', 155),
            'url': 'https://api.github.com/repos/316824/XphOS/releases/155'}
        self.assertEqual(self.store.companion_for(value), 'butter')
        self.assertEqual(self.store.lookup(value), 'butter')

    def test_directory_and_lookup_permission_errors_do_not_randomize(self):
        with patch.object(Path, 'resolve', side_effect=PermissionError('denied')):
            with self.assertRaises(companions.CompanionStoreError):
                companions.CompanionStore(self.root, chooser=self.choose)
        with patch.object(Path, 'exists', side_effect=PermissionError('denied')):
            with self.assertRaises(companions.CompanionStoreError):
                self.store.lookup(release('v1.5', 155))
        self.choose.assert_not_called()

    def test_same_tag_gains_release_id_and_same_id_gains_new_tag(self):
        self.assertEqual(self.store.companion_for(release('v1.5')), 'butter')
        self.assertEqual(self.store.companion_for(release('v1.5', 155)), 'butter')
        self.assertEqual(self.store.companion_for(release('Windows-v1.5', 155)), 'butter')
        self.assertEqual(self.store.companion_for(release('Windows-v1.5')), 'butter')
        self.assertEqual(self.rows(), [(155, 'butter')])
        self.choose.assert_called_once_with(companions.COMPANIONS)

    def test_different_release_tags_are_not_normalized_as_the_same_version(self):
        self.assertEqual(self.store.companion_for(release('v1.5', 155)), 'butter')
        self.assertEqual(self.store.companion_for(release('Windows-v1.5', 156)), 'mint')
        self.assertEqual(len(self.rows()), 2)

    def test_reused_tag_with_different_id_is_an_explicit_identity_conflict(self):
        self.store.companion_for(release('v1.5', 155))
        with self.assertRaises(companions.CompanionStoreError):
            self.store.companion_for(release('v1.5', 156))
        self.assertEqual(self.rows(), [(155, 'butter')])
        self.assertEqual(self.store.companion_for(release('v1.5', 155)), 'butter')
        self.choose.assert_called_once()

    def test_equal_offline_alias_can_merge_without_changing_either_picture(self):
        store = companions.CompanionStore(self.root, chooser=lambda _: 'mint')
        store.companion_for(release('v1.5', 155))
        store.companion_for(release('renamed-v1.5'))
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(store.companion_for(release('renamed-v1.5', 155)), 'mint')
        self.assertEqual(self.rows(), [(155, 'mint')])
        self.assertEqual(store.companion_for(release('v1.5')), 'mint')

    def test_conflicting_offline_alias_is_not_silently_replaced(self):
        self.store.companion_for(release('v1.5', 155))
        self.store.companion_for(release('renamed-v1.5'))
        before = self.rows()
        with self.assertRaises(companions.CompanionStoreError):
            self.store.companion_for(release('renamed-v1.5', 155))
        self.assertEqual(self.rows(), before)
        self.assertEqual(self.store.companion_for(release('v1.5')), 'butter')
        self.assertEqual(self.store.companion_for(release('renamed-v1.5')), 'mint')

    def test_batch_conflict_rolls_back_new_assignments_before_it(self):
        self.store.companion_for(release('old', 1))
        with self.assertRaises(companions.CompanionStoreError):
            self.store.assign_many([release('new', 2), release('old', 3)])
        self.assertEqual(self.rows(), [(1, 'butter')])

    def test_clearing_update_cache_does_not_clear_the_persistent_store(self):
        initial = self.store.companion_for(release('v1.5', 155))
        cache = self.root/'update-cache'
        cache.mkdir()
        (cache/'release-cache.json').write_text('{}', encoding='utf-8')
        shutil.rmtree(cache)
        os.utime(self.store.db_path, (946684800, 946684800))
        self.assertEqual(companions.CompanionStore(self.root).companion_for(release('v1.5', 155)), initial)
        self.assertEqual(self.store.db_path.parent, self.root)
        self.choose.assert_called_once()

    def test_bad_metadata_is_rejected_before_creating_a_store(self):
        values = [release('../bad'), release('white space'), release('v1.5', True),
            release('v1.5', -1), release('v1.5', '155'), release('v1.5', 2**64),
            {**release('v1.5'), 'repository_id': 999},
            {**release('v1.5'), 'html_url': 'https://evil.test/v1.5'},
            {'tag': 'v1.5', 'payload': {'tag_name': 'v1.6'}}]
        for value in values:
            with self.subTest(value=value), self.assertRaises(companions.CompanionStoreError):
                self.store.companion_for(value)
        self.assertFalse(self.store.db_path.exists())
        self.choose.assert_not_called()

    def test_unknown_saved_companion_is_reported_without_reroll(self):
        self.store.companion_for(release('v1.5', 155))
        with closing(sqlite3.connect(self.store.db_path)) as connection, connection:
            connection.execute('PRAGMA ignore_check_constraints=ON')
            connection.execute("UPDATE companion_assignments SET companion='unknown'")
        with self.assertRaises(companions.CompanionStoreError):
            self.store.companion_for(release('v1.5', 155))
        self.assertEqual(self.rows(), [(155, 'unknown')])
        self.choose.assert_called_once()

    def test_missing_schema_and_wrong_namespace_do_not_reinitialize(self):
        self.store.companion_for(release('v1.5', 155))
        self.execute('UPDATE companion_schema SET repository_id=999')
        before = self.store.db_path.read_bytes()
        with self.assertRaises(companions.CompanionStoreError):
            self.store.companion_for(release('v1.6', 156))
        self.assertEqual(self.store.db_path.read_bytes(), before)
        self.execute('UPDATE companion_schema SET repository_id=1439447592')
        self.execute('DROP TABLE companion_tags')
        with self.assertRaises(companions.CompanionStoreError):
            self.store.companion_for(release('v1.5', 155))
        self.assertEqual(self.rows(), [(155, 'butter')])

    def test_damaged_and_truncated_database_are_left_intact(self):
        self.store.companion_for(release('v1.5', 155))
        self.store.db_path.write_bytes(b'not-a-sqlite-database')
        with self.assertRaises(companions.CompanionStoreError):
            self.store.companion_for(release('v1.5', 155))
        self.assertEqual(self.store.db_path.read_bytes(), b'not-a-sqlite-database')
        self.store.db_path.write_bytes(b'')
        with self.assertRaises(companions.CompanionStoreError):
            self.store.companion_for(release('v1.5', 155))
        self.assertEqual(self.store.db_path.read_bytes(), b'')
        self.choose.assert_called_once()

    def test_write_permission_failure_does_not_return_a_new_random_value(self):
        self.store.companion_for(release('v1.5', 155))
        before = self.store.db_path.read_bytes()
        with patch.object(companions.sqlite3, 'connect', side_effect=sqlite3.OperationalError('readonly database')):
            with self.assertRaises(companions.CompanionStoreError):
                self.store.companion_for(release('v1.6', 156))
        self.assertEqual(self.store.db_path.read_bytes(), before)
        self.choose.assert_called_once()

    def test_invalid_random_choice_cannot_partially_commit_a_batch(self):
        self.store.companion_for(release('v1.5', 155))
        self.store._choose = Mock(side_effect=['mint', 'not-an-asset'])
        with self.assertRaises(companions.CompanionStoreError):
            self.store.assign_many([release('v1.6', 156), release('v1.7', 157)])
        self.assertEqual(self.rows(), [(155, 'butter')])

    def test_multiple_processes_agree_on_first_assignment(self):
        # Start from a brand-new database to exercise initialization races too.
        module_dir = str(Path(companions.__file__).parent)
        child = ('import sys;sys.path.insert(0,sys.argv[1]);'
            'from version_companions import CompanionStore;'
            'value=CompanionStore(sys.argv[2],chooser=lambda _:sys.argv[3]).companion_for('
            '{"tag_name":"v1.5","id":155});print(value)')
        env = {**os.environ, 'PYTHONUTF8': '1'}
        processes = [subprocess.Popen([sys.executable, '-c', child, module_dir, str(self.root), name],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', env=env)
            for name in companions.COMPANIONS*2]
        try:
            results = [process.communicate(timeout=30) for process in processes]
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill(); process.communicate()
        for process, (stdout, stderr) in zip(processes, results):
            self.assertEqual(process.returncode, 0, stderr)
            self.assertEqual(stderr, '')
            self.assertIn(stdout.strip(), companions.COMPANIONS)
        values = {stdout.strip() for stdout, _ in results}
        self.assertEqual(len(values), 1)
        self.assertEqual(len(self.rows()), 1)


if __name__ == '__main__':
    unittest.main()
