"""Permanent, local release-to-companion assignments, separate from caches.

Only the first assignment is random. Existing rows are never rerolled, expired
or recreated on corruption. Keep this database in the existing user-data root
when replacing the executable. Explicitly deleting all user data also deletes
these assignments; that cannot be recovered by generating a new random value.
"""
from dataclasses import dataclass
import os
from pathlib import Path
import secrets
import sqlite3
import time

import github_repository as repository

COMPANIONS = ('butter', 'mint', 'calico')
DATABASE_NAME = 'version-companions.sqlite3'
SCHEMA_VERSION = 1
_MAX_ID = 2**63 - 1


class CompanionStoreError(OSError):
    """The old assignment must be preserved, rather than silently replaced."""


@dataclass(frozen=True)
class _Identity:
    tag: str
    release_id: int | None


def _identity(release):
    if isinstance(release, dict):
        tag = release.get('tag', release.get('tag_name'))
        payload = release.get('payload', release)
        url = release.get('html_url', release.get('url'))
    else:
        tag = getattr(release, 'tag', None)
        payload = getattr(release, 'payload', {})
        url = getattr(release, 'url', None)
    if (not isinstance(tag, str) or not 1 <= len(tag) <= 128
            or any(ord(c) <= 32 or ord(c) == 127 or c in '/\\' for c in tag)):
        raise CompanionStoreError('版本标识无效，未分配新的插画。')
    if not isinstance(payload, dict):
        raise CompanionStoreError('版本身份数据无效，未分配新的插画。')
    if payload.get('tag_name', tag) != tag:
        raise CompanionStoreError('版本标签与发布记录不一致，原插画对应关系未改动。')
    if payload.get('repository_id', repository.REPOSITORY_ID) != repository.REPOSITORY_ID:
        raise CompanionStoreError('发布记录不属于当前官方仓库。')
    if url is not None:
        page = repository.release_page(url)
        if page is None or page[1] != tag:
            raise CompanionStoreError('版本插画只能对应官方发布页。')
    release_id = payload.get('id')
    if release_id is not None and (not isinstance(release_id, int)
            or isinstance(release_id, bool) or not 1 <= release_id <= _MAX_ID):
        raise CompanionStoreError('发布记录 ID 无效，未重新随机插画。')
    return _Identity(tag, release_id)


class CompanionStore:
    """Small transactions use fresh connections, safe across threads/processes.

    ``companion_for(StoryRelease)`` returns butter/mint/calico.
    ``assign_many(releases)`` atomically returns the same-order tuple of names.
    Pass an AppState ``data_dir`` (or a temporary test directory), never its
    update-cache subdirectory. ``chooser`` is injectable only for testing.
    """
    def __init__(self, data_dir=None, *, chooser=None):
        if data_dir is None:
            base = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')
            data_dir = base / 'PawchiveDownloader'
        try:
            self.data_dir = Path(data_dir).expanduser().resolve()
        except (OSError, ValueError, TypeError) as error:
            raise CompanionStoreError('版本插画对应目录不可用；未创建或重新随机。') from error
        self.db_path = self.data_dir / DATABASE_NAME
        self._choose = chooser or secrets.choice

    def close(self):
        """No live connection is retained between assignments."""

    def companion_for(self, release):
        return self.assign_many((release,))[0]

    def lookup(self, release):
        """Read an existing assignment without creating files, aliases or rows."""
        identity = _identity(release)
        connection = None
        try:
            if not self.db_path.exists():
                return None
            connection = sqlite3.connect(self.db_path.as_uri()+'?mode=ro', uri=True,
                timeout=10, isolation_level=None)
            connection.row_factory = sqlite3.Row
            connection.execute('BEGIN')
            self._prepare_schema(connection, may_initialize=False)
            by_id, by_tag = self._find(connection, identity)
            if by_id is not None and by_tag is not None and by_id['id'] != by_tag['id']:
                if by_tag['release_id'] is not None or by_id['companion'] != by_tag['companion']:
                    raise CompanionStoreError('发布 ID 与原标签插画对应冲突；原记录未改动。')
            row = by_id or by_tag
            if (row is not None and identity.release_id is not None
                    and row['release_id'] is not None and row['release_id'] != identity.release_id):
                raise CompanionStoreError('原标签已对应另一发布 ID；原记录未改动。')
            return row['companion'] if row is not None else None
        except CompanionStoreError:
            raise
        except (OSError, sqlite3.Error, ValueError, TypeError, IndexError, KeyError) as error:
            raise CompanionStoreError('无法安全读取原版本插画对应记录；未创建或重新随机。') from error
        finally:
            if connection is not None:
                connection.close()

    def assign_many(self, releases):
        identities = tuple(_identity(release) for release in releases)
        if not identities:
            return ()
        connection = None
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            existed = self.db_path.exists()
            if existed:
                # Another first-start process may still be initializing its
                # new empty SQLite file. Wait briefly; never initialize an old
                # truncated file ourselves or reroll a lost assignment.
                deadline = time.monotonic() + 2.0
                while self.db_path.is_file() and self.db_path.stat().st_size == 0 and time.monotonic() < deadline:
                    time.sleep(.01)
                if not self.db_path.is_file() or self.db_path.stat().st_size == 0:
                    raise CompanionStoreError('版本插画对应记录为空或不可读，请保留原文件并恢复备份；未重新随机。')
            connection = sqlite3.connect(self.db_path, timeout=10, isolation_level=None)
            connection.row_factory = sqlite3.Row
            connection.execute('PRAGMA foreign_keys=ON')
            connection.execute('PRAGMA synchronous=FULL')
            connection.execute('BEGIN IMMEDIATE')
            self._prepare_schema(connection, may_initialize=not existed)
            result = tuple(self._assign(connection, identity) for identity in identities)
            connection.execute('COMMIT')
            return result
        except CompanionStoreError:
            if connection is not None and connection.in_transaction:
                try:
                    connection.execute('ROLLBACK')
                except sqlite3.Error:
                    pass
            raise
        except (OSError, sqlite3.Error, ValueError, TypeError, IndexError, KeyError) as error:
            if connection is not None and connection.in_transaction:
                try:
                    connection.execute('ROLLBACK')
                except sqlite3.Error:
                    pass
            raise CompanionStoreError('无法安全读取或保存版本插画对应记录；原记录保留，未重新随机。') from error
        finally:
            if connection is not None:
                connection.close()

    @staticmethod
    def _prepare_schema(connection, *, may_initialize):
        expected = {'companion_schema', 'companion_assignments', 'companion_tags'}
        present = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        fresh = not present and may_initialize
        if fresh:
            connection.execute('CREATE TABLE companion_schema('
                'singleton INTEGER PRIMARY KEY CHECK(singleton=1),schema_version INTEGER NOT NULL,'
                'repository_id INTEGER NOT NULL)')
            connection.execute('CREATE TABLE companion_assignments('
                'id INTEGER PRIMARY KEY,repository_id INTEGER NOT NULL,release_id INTEGER,'
                "companion TEXT NOT NULL CHECK(companion IN ('butter','mint','calico')) ,"
                'UNIQUE(repository_id,release_id))')
            connection.execute('CREATE TABLE companion_tags('
                'repository_id INTEGER NOT NULL,tag TEXT NOT NULL,'
                'assignment_id INTEGER NOT NULL REFERENCES companion_assignments(id),'
                'PRIMARY KEY(repository_id,tag))')
            connection.execute('INSERT INTO companion_schema VALUES(1,?,?)',
                (SCHEMA_VERSION, repository.REPOSITORY_ID))
        elif not expected.issubset(present):
            raise CompanionStoreError('版本插画对应数据库结构不完整；未新建或重置原数据库。')
        rows = connection.execute('SELECT singleton,schema_version,repository_id FROM companion_schema').fetchall()
        if len(rows) != 1 or tuple(rows[0]) != (1, SCHEMA_VERSION, repository.REPOSITORY_ID):
            raise CompanionStoreError('版本插画对应数据库身份或版本不匹配；未重置原记录。')
        columns = {
            'companion_schema': ('singleton', 'schema_version', 'repository_id'),
            'companion_assignments': ('id', 'repository_id', 'release_id', 'companion'),
            'companion_tags': ('repository_id', 'tag', 'assignment_id'),
        }
        for table, required in columns.items():
            actual = tuple(row['name'] for row in connection.execute('PRAGMA table_info('+table+')'))
            if actual != required:
                raise CompanionStoreError('版本插画对应数据库列结构不匹配；未重新分配。')
        if connection.execute('PRAGMA foreign_key_check').fetchone() is not None:
            raise CompanionStoreError('版本插画对应记录关联损坏；未重新分配。')
        if not fresh and connection.execute('SELECT id FROM companion_assignments LIMIT 1').fetchone() is None:
            raise CompanionStoreError('原版本插画对应记录异常为空；未重建或重新随机。')

    @staticmethod
    def _valid_row(row):
        if row is not None:
            if (row['repository_id'] != repository.REPOSITORY_ID
                    or row['companion'] not in COMPANIONS
                    or not isinstance(row['id'], int) or row['id'] <= 0
                    or (row['release_id'] is not None and (not isinstance(row['release_id'], int)
                        or not 1 <= row['release_id'] <= _MAX_ID))):
                raise CompanionStoreError('已保存的版本插画对应值无效；未重新随机。')
        return row

    def _find(self, connection, identity):
        repo = repository.REPOSITORY_ID
        by_id = self._valid_row(connection.execute(
            'SELECT * FROM companion_assignments WHERE repository_id=? AND release_id=?',
            (repo, identity.release_id)).fetchone()) if identity.release_id is not None else None
        by_tag = self._valid_row(connection.execute(
            'SELECT a.* FROM companion_tags t JOIN companion_assignments a ON t.assignment_id=a.id '
            'WHERE t.repository_id=? AND t.tag=?', (repo, identity.tag)).fetchone())
        return by_id, by_tag

    def _assign(self, connection, identity):
        repo = repository.REPOSITORY_ID
        by_id, by_tag = self._find(connection, identity)
        if by_id is not None and by_tag is not None and by_id['id'] != by_tag['id']:
            if by_tag['release_id'] is not None or by_id['companion'] != by_tag['companion']:
                raise CompanionStoreError('发布 ID 与原标签插画对应冲突；两份原记录均保留，请先核对。')
            # An already-known release gained an offline-created tag alias.
            # Identical artwork can be merged without changing either image.
            connection.execute('UPDATE companion_tags SET assignment_id=? WHERE assignment_id=?',
                (by_id['id'], by_tag['id']))
            connection.execute('DELETE FROM companion_assignments WHERE id=? AND release_id IS NULL',
                (by_tag['id'],))
            row = by_id
        else:
            row = by_id or by_tag
        if row is not None and identity.release_id is not None:
            if row['release_id'] is None:
                connection.execute('UPDATE companion_assignments SET release_id=? WHERE id=?',
                    (identity.release_id, row['id']))
            elif row['release_id'] != identity.release_id:
                raise CompanionStoreError('原标签已对应另一发布 ID；未改动已显示的插画。')
        if row is None:
            companion = self._choose(COMPANIONS)
            if companion not in COMPANIONS:
                raise CompanionStoreError('随机分配器返回未知插画；未保存无效对应。')
            cursor = connection.execute(
                'INSERT INTO companion_assignments(repository_id,release_id,companion) VALUES(?,?,?)',
                (repo, identity.release_id, companion))
            assignment_id = cursor.lastrowid
        else:
            companion = row['companion']
            assignment_id = row['id']
        connection.execute('INSERT OR IGNORE INTO companion_tags(repository_id,tag,assignment_id) VALUES(?,?,?)',
            (repo, identity.tag, assignment_id))
        return companion
