"""Production transfer integration against a real offline HTTP origin."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
from threading import Thread
import time
from urllib.parse import urlparse
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

import requests
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication

import download_pawchive_images as desktop
from download_journal import DownloadJournal
import pixiv_plugin as pixiv
from pixiv_core.downloader import PixivDownloader
from pixiv_core.models import DownloadOptions, Illustration
from pawchive_integrity import post_metadata_url, source_digests
from stream_resume import ByteProgress
from test_download_resume import FILE, PNG, POST, PROFILE, Response, Session
from test_pixiv_plugin import OLD, PROFILE as PIXIV_PROFILE, post as pixiv_post, Response as PixivResponse


BLOCK = 256 * 1024
BODY = PNG + b'x' * (4 * BLOCK)
ETAG = '"offline-file-v1"'


@contextmanager
def local_origin(receive):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            receive(self)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def reply(handler, body=b'', *, status=200, headers=None, disconnect=False):
    handler.send_response(status)
    fields = {'Content-Length': str(len(body)), 'Content-Type': 'image/png',
              'ETag': ETAG, **(headers or {})}
    for name, value in fields.items():
        handler.send_header(name, value)
    handler.end_headers()
    handler.wfile.write(body)
    handler.wfile.flush()
    if disconnect:
        handler.connection.shutdown(socket.SHUT_RDWR)
        handler.close_connection = True


@contextmanager
def routed_session(origin):
    """Only redirect approved fixture URLs to loopback inside these tests."""
    session = requests.Session()
    session.trust_env = False
    original_get = session.get

    def get(url, **kwargs):
        parsed = urlparse(url)
        if parsed.hostname not in {'file.pawchive.pw', 'pawchive.pw', 'i.pximg.net'}:
            raise AssertionError('Unexpected fixture host.')
        return original_get(origin + parsed.path, **kwargs)

    session.get = get
    try:
        yield session
    finally:
        session.close()


class TransportIntegrityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='xphos-integrity-')
        self.root = Path(self.temp.name)
        self.folder = self.root / 'saved'
        self.folder.mkdir()
        self.journal = DownloadJournal(self.root / 'pawchive')
        self.plugin = pixiv.PixivDownloader(self.root / 'pixiv')

    def tearDown(self):
        self.journal.close()
        self.plugin.journal.close()
        self.temp.cleanup()

    def test_legacy_pawchive_retries_same_partial_and_verifies_md5(self):
        worker=desktop.Worker(self.folder,PROFILE,'newest',True)
        worker.wait_interruptibly=lambda _:None
        errors=[];done=[];calls=[]
        worker.failed.connect(errors.append);worker.finished_ok.connect(done.append)
        expected=('md5',hashlib.md5(PNG,usedforsecurity=False).hexdigest())
        from pawchive_integrity import asset_path
        class RetrySession(Session):
            def get(self,url,**kwargs):
                if url!=FILE:return super().get(url,**kwargs)
                offset=kwargs['headers'].get('Range')
                calls.append(offset)
                if len(calls)==1:
                    first=Response(PNG,headers={'content-length':str(len(PNG)),'etag':ETAG})
                    def broken(size):
                        yield PNG[:40]
                        raise requests.exceptions.ChunkedEncodingError('simulated disconnect')
                    first.iter_content=broken
                    return first
                return Response(PNG[40:],206,{'content-range':f'bytes 40-{len(PNG)-1}/{len(PNG)}',
                    'content-length':str(len(PNG)-40),'etag':ETAG})
        session=RetrySession(worker)
        with patch('requests.Session',return_value=session),patch('pawchive_integrity.fetch_post_checksums',return_value=({asset_path(FILE):expected},'')):
            worker.run()
        self.assertEqual(errors,[])
        self.assertEqual(done,[1])
        self.assertEqual(calls,[None,'bytes=40-'])
        self.assertEqual(next(self.folder.rglob('*.png')).read_bytes(),PNG)

    def paw_worker(self, resume=None, file_url=FILE):
        if resume is None:
            config = dict(folder=str(self.folder), profile=PROFILE, queue_task=True,
                          by_title=False, order='newest', selected_post_urls=[POST],
                          static_plan=[dict(url=file_url, name='one.png', save_name='one.png',
                                            relative_dir='', post_url=POST, title='Test', direct=False,
                                            date='2026-11-01', index=0)])
            resume = self.journal.create(config)
        worker = desktop.Worker(self.folder, PROFILE, 'newest', False,
                                journal=self.journal, resume_job_id=resume)
        worker.wait_interruptibly = lambda _: None
        return worker

    def pixiv_worker(self, identifier=None):
        if identifier is None:
            config = dict(profile=PIXIV_PROFILE, folder=str(self.folder), by_title=False,
                          queue_rename_order=True, content_mode='all')
            prep = pixiv.PixivQueuePreparationWorker(
                self.plugin.journal, pixiv.assign_pixiv_plans([pixiv_post()], config), config)
            results, failures = [], []
            prep.result.connect(results.append)
            prep.failed.connect(failures.append)
            prep.run()
            self.assertFalse(failures, failures)
            identifier = results[0][0]['metadata']['job_id']
        worker = pixiv.PixivDownloadWorker(self.plugin, self.plugin.journal, identifier)
        worker._wait = lambda _: None
        return worker

    def run_pixiv(self, worker, session):
        @contextmanager
        def client():
            from types import SimpleNamespace
            yield SimpleNamespace(session=session, _throttle_request=lambda: None)

        done, failures = [], []
        worker.finished_ok.connect(done.append)
        worker.failed.connect(failures.append)
        with patch.object(self.plugin, 'client', client):
            worker.run()
        return done, failures

    def test_pawchive_actual_socket_disconnect_resumes_and_checks_source_md5(self):
        requests_seen = []
        metadata_calls = []
        expected = hashlib.md5(BODY, usedforsecurity=False).hexdigest()

        def receive(handler):
            if handler.path.startswith('/api/v1/'):
                metadata_calls.append(handler.path)
                reply(handler, json.dumps({'post': {'file': {'path': urlparse(FILE).path[5:],
                                                            'md5': expected}, 'attachments': []}}).encode(),
                      headers={'Content-Type': 'application/json'})
                return
            requested = handler.headers.get('Range')
            requests_seen.append((requested, handler.headers.get('If-Range')))
            if len(requests_seen) == 1:
                reply(handler, BODY[:BLOCK], headers={'Content-Length': str(len(BODY))}, disconnect=True)
            else:
                offset = int(requested[6:-1])
                reply(handler, BODY[offset:], status=206, headers={
                    'Content-Range': f'bytes {offset}-{len(BODY)-1}/{len(BODY)}'})

        worker = self.paw_worker()
        done, failures = [], []
        worker.finished_ok.connect(done.append)
        worker.failed.connect(failures.append)
        with local_origin(receive) as origin, routed_session(origin) as session:
            # Pawchive rebuilds its session on retries; route each call locally.
            with patch('resumable_worker.create_session', return_value=session):
                worker.run()
        self.assertEqual(failures, [])
        self.assertEqual(done, [1])
        self.assertEqual(requests_seen, [(None, None), (f'bytes={BLOCK}-', ETAG)])
        self.assertEqual(len(metadata_calls), 1)
        self.assertEqual((self.folder / 'one.png').read_bytes(), BODY)
        record = self.journal.load(worker.job_id)['files'][0]
        self.assertEqual(record['source_checksum_status'], 'verified-md5')
        self.assertEqual(record['expected_md5'], expected)
        self.assertFalse(Path(record['part']).exists())

    def test_pawchive_md5_mismatch_retries_full_once_and_records_failed(self):
        for repaired in (True, False):
            with self.subTest(repaired=repaired):
                self.folder = self.root / str(repaired)
                self.folder.mkdir()
                worker = self.paw_worker()
                session = Session(worker)
                original = session.get
                calls = []
                expected = hashlib.md5(PNG, usedforsecurity=False).hexdigest()

                def get(url, **kwargs):
                    if url.startswith('https://pawchive.pw/api/v1/'):
                        return Response(json.dumps({'file': {'path': urlparse(FILE).path[5:],
                                                              'md5': expected}}).encode())
                    if url == FILE:
                        calls.append(kwargs['headers'])
                        data = PNG if repaired and len(calls) == 2 else PNG[:-1] + b'!'
                        return Response(data, headers={'content-length': str(len(data))})
                    return original(url, **kwargs)

                session.get = get
                with patch('resumable_worker.create_session', return_value=session):
                    worker.run()
                job = self.journal.load(worker.job_id)
                record = job['files'][0]
                self.assertEqual(len(calls), 2)
                self.assertFalse(any('Range' in request for request in calls))
                self.assertFalse(Path(record['part']).exists())
                if repaired:
                    self.assertEqual(record['source_checksum_status'], 'verified-md5')
                    self.assertEqual((self.folder / 'one.png').read_bytes(), PNG)
                else:
                    self.assertEqual(job['status'], 'failed')
                    self.assertEqual(record['status'], 'failed')
                    self.assertEqual(record['source_checksum_status'], 'mismatch')
                    self.assertFalse((self.folder / 'one.png').exists())

    def test_metadata_uses_content_path_sha256_and_never_matches_filename(self):
        digest = hashlib.sha256(PNG).hexdigest()
        path = f'/{digest[:2]}/{digest[2:4]}/{digest}.png'
        parsed = source_digests({'post': {'file': {'name': 'one.png', 'path': path}}}, POST)
        self.assertEqual(parsed, {'/data' + path: ('sha256', digest)})
        self.assertEqual(post_metadata_url(POST), POST.replace('pawchive.pw/', 'pawchive.pw/api/v1/'))
        with self.assertRaises(ValueError):
            source_digests({'post': {'id': 'other', 'file': {'path': path}}}, POST)

    def test_queue_does_not_replenish_checksum_retry_until_user_requests_it(self):
        from download_scheduler import DownloadScheduler

        first = self.paw_worker()
        identifier = first.job_id
        calls = []
        correct = False
        expected = hashlib.md5(PNG, usedforsecurity=False).hexdigest()
        created = []

        def factory(_task):
            worker = self.paw_worker(identifier)
            created.append(worker)
            return worker

        session = Session(first)

        def get(url, **kwargs):
            if url.startswith('https://pawchive.pw/api/v1/'):
                return Response(json.dumps({'file': {'path': urlparse(FILE).path[5:],
                                                      'md5': expected}}).encode())
            self.assertEqual(url, FILE)
            calls.append(kwargs['headers'])
            return Response(PNG if correct else PNG[:-1])

        session.get = get
        scheduler = DownloadScheduler(factory)
        scheduler.AUTO_RETRY_DELAY_MS = 10
        task = scheduler.add_task(dict(title='Album', url=POST, formats=['.png']))

        def wait_for(condition):
            deadline = time.monotonic() + 5
            while not condition() and time.monotonic() < deadline:
                self.qt.processEvents()
                time.sleep(.002)
            self.assertTrue(condition())

        try:
            with patch('resumable_worker.create_session', return_value=session):
                scheduler.start()
                wait_for(lambda: task.state=='failed' and not scheduler._workers)
                deadline = time.monotonic() + .1
                while time.monotonic() < deadline:
                    self.qt.processEvents()
                    time.sleep(.002)
                self.assertTrue(task.metadata['terminal_integrity_failure'])
                self.assertFalse(scheduler._retry_timer.isActive())
                self.assertEqual(len(created), 1)
                self.assertEqual(len(calls), 2)
                self.assertFalse((self.folder / 'one.png').exists())
                correct = True
                self.assertTrue(scheduler.retry(task.id))
                wait_for(lambda: task.state=='completed' and not scheduler._workers)
                self.assertNotIn('terminal_integrity_failure', task.metadata)
                self.assertEqual(len(created), 2)
                self.assertEqual(len(calls), 3)
                self.assertEqual((self.folder / 'one.png').read_bytes(), PNG)
        finally:
            scheduler.stop()
            deadline = time.monotonic() + 5
            while scheduler._workers and time.monotonic() < deadline:
                self.qt.processEvents()
                time.sleep(.002)
            scheduler.deleteLater()
            self.qt.processEvents()

    def test_pixiv_actual_disconnect_new_worker_uses_saved_range_and_if_range(self):
        requests_seen = []
        recovering = False

        def receive(handler):
            requested = handler.headers.get('Range')
            requests_seen.append((requested, handler.headers.get('If-Range')))
            if not recovering:
                if len(requests_seen) == 1:
                    reply(handler, BODY[:BLOCK], headers={'Content-Length': str(len(BODY))}, disconnect=True)
                else:
                    reply(handler, status=503)
            else:
                offset = int(requested[6:-1])
                reply(handler, BODY[offset:], status=206, headers={
                    'Content-Range': f'bytes {offset}-{len(BODY)-1}/{len(BODY)}'})

        first = self.pixiv_worker()
        with local_origin(receive) as origin, routed_session(origin) as session:
            done, failures = self.run_pixiv(first, session)
            self.assertFalse(done)
            self.assertTrue(failures)
            record = self.plugin.journal.load(first.job_id)['files'][0]
            self.assertEqual(record['etag'], ETAG)
            self.assertEqual(Path(record['part']).stat().st_size, BLOCK)
            recovering = True
            second = self.pixiv_worker(first.job_id)
            done, failures = self.run_pixiv(second, session)
        self.assertEqual(failures, [])
        self.assertEqual(done, [1])
        self.assertEqual(requests_seen[-1], (f'bytes={BLOCK}-', ETAG))
        self.assertEqual((self.folder / '1.png').read_bytes(), BODY)
        self.assertFalse(Path(record['part']).exists())

    def test_pixiv_falls_back_to_full_for_416_or_bad_range(self):
        for mode in ('416', 'bad-start', 'bad-length', 'changed-validator', 'ignored'):
            with self.subTest(mode=mode):
                from types import SimpleNamespace
                self.folder = self.root / mode
                self.folder.mkdir()
                worker = self.pixiv_worker()
                calls = []

                def get(url, **kwargs):
                    calls.append(kwargs['headers'])
                    if len(calls) == 1:
                        return PixivResponse(b'abc', headers={'Content-Length': '6', 'ETag': ETAG})
                    if len(calls) == 2 and mode != 'ignored':
                        if mode == '416':
                            return PixivResponse(b'', status=416)
                        headers = {'Content-Range': 'bytes 3-5/6', 'Content-Length': '3', 'ETag': ETAG}
                        if mode == 'bad-start': headers['Content-Range'] = 'bytes 2-5/6'
                        if mode == 'bad-length': headers['Content-Length'] = '2'
                        if mode == 'changed-validator': headers['ETag'] = '"changed"'
                        return PixivResponse(b'def', status=206, headers=headers)
                    return PixivResponse(b'uvwxyz')

                done, failures = self.run_pixiv(worker, SimpleNamespace(get=get))
                self.assertEqual(failures, [])
                self.assertEqual(done, [1])
                self.assertEqual((self.folder / '1.png').read_bytes(), b'uvwxyz')
                self.assertEqual(calls[1]['Range'], 'bytes=3-')
                if mode != 'ignored':
                    self.assertNotIn('Range', calls[2])

    def test_standalone_pixiv_reuses_partial_after_real_disconnect(self):
        calls = []

        def receive(handler):
            requested = handler.headers.get('Range')
            calls.append(requested)
            if not requested:
                reply(handler, BODY[:BLOCK], headers={'Content-Length': str(len(BODY))}, disconnect=True)
            else:
                offset = int(requested[6:-1])
                reply(handler, BODY[offset:], status=206, headers={
                    'Content-Range': f'bytes {offset}-{len(BODY)-1}/{len(BODY)}'})

        artwork = Illustration('100', 'Album', 'https://www.pixiv.net/artworks/100', '',
                               original_urls=(OLD,))
        opts = DownloadOptions(self.folder)
        with local_origin(receive) as origin, routed_session(origin) as session:
            first = PixivDownloader(session=session, retries=0, delay=0).download_illustration(artwork, opts)
            self.assertTrue(first.errors)
            self.assertTrue(list(self.folder.rglob('*.part')))
            second = PixivDownloader(session=session, retries=0, delay=0).download_illustration(artwork, opts)
        self.assertEqual(second.errors, [])
        self.assertEqual(calls, [None, f'bytes={BLOCK}-'])
        self.assertEqual(second.files[0].read_bytes(), BODY)
        self.assertFalse(list(self.folder.rglob('*.part')))

    def test_dual_progress_threshold(self):
        with patch('stream_resume.time.monotonic', side_effect=[0, .079, .080, .160, .161]):
            progress = ByteProgress(0)
            self.assertFalse(progress.ready(BLOCK))
            self.assertTrue(progress.ready(2*BLOCK))
            self.assertFalse(progress.ready(2*BLOCK+1))
            self.assertTrue(progress.ready(3*BLOCK))

    def test_pixiv_high_speed_local_stream_reports_sparse_updates_on_worker_thread(self):
        count = 256   # 64 MiB, offered at 125 MiB/s over loopback.
        packet = b'x' * BLOCK
        length = count * BLOCK

        def receive(handler):
            handler.send_response(200)
            handler.send_header('Content-Length', str(length))
            handler.send_header('Content-Type', 'image/png')
            handler.end_headers()
            started = time.monotonic()
            for i in range(count):
                handler.wfile.write(packet)
                delay = started + (i+1)*BLOCK/(125*1024*1024) - time.monotonic()
                if delay > 0:
                    time.sleep(delay)

        @contextmanager
        def client():
            from types import SimpleNamespace
            with routed_session(origin) as session:
                yield SimpleNamespace(session=session, _throttle_request=lambda: None)

        worker = self.pixiv_worker()
        samples, failures, done, heartbeat = [], [], [], []
        worker.progress.connect(lambda _name, received, _total: samples.append((time.monotonic(), received)),
                                Qt.ConnectionType.DirectConnection)
        worker.finished_ok.connect(done.append)
        worker.failed.connect(failures.append)
        timer = QTimer()
        timer.setInterval(10)
        timer.timeout.connect(lambda: heartbeat.append(time.monotonic()))
        with local_origin(receive) as origin, patch.object(self.plugin, 'client', client):
            started = time.monotonic()
            timer.start()
            worker.start()
            try:
                while worker.isRunning() and time.monotonic() - started < 15:
                    self.qt.processEvents()
                    time.sleep(.002)
            finally:
                if worker.isRunning():
                    worker.requestInterruption()
                    worker.wait(5000)
                self.qt.processEvents()
                timer.stop()
        self.assertEqual(failures, [])
        self.assertEqual(done, [1])
        self.assertGreaterEqual(len(samples), 5)
        self.assertLess(len(samples), count//2)
        self.assertEqual(samples[-1][1], length)
        normal_updates = samples[1:-1]
        for earlier, later in zip(normal_updates, normal_updates[1:]):
            self.assertGreaterEqual(later[0] - earlier[0], .079)
            self.assertGreaterEqual(later[1] - earlier[1], BLOCK)
        self.assertGreaterEqual(len(heartbeat), 8)
        self.assertLess(max(b-a for a,b in zip(heartbeat,heartbeat[1:])), .15)
        self.assertEqual((self.folder/'1.png').stat().st_size,length)
        intervals = [b[0]-a[0] for a,b in zip(normal_updates,normal_updates[1:])]
        byte_steps = [b[1]-a[1] for a,b in zip(normal_updates,normal_updates[1:])]
        rate = length / max(.001, samples[-1][0]-samples[1][0]) / (1024*1024)
        print(f'Pixiv loopback: {length//(1024*1024)} MiB, {rate:.1f} MiB/s, '
              f'{len(samples)} signals including initial/final, '
              f'minimum streamed interval {min(intervals)*1000:.1f} ms, '
              f'minimum byte step {min(byte_steps)}, '
              f'maximum GUI heartbeat gap {max(b-a for a,b in zip(heartbeat,heartbeat[1:]))*1000:.1f} ms',
              flush=True)


if __name__ == '__main__':
    unittest.main()
