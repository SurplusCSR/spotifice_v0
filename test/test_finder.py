import shutil
import socket
import subprocess
import tempfile
from pathlib import Path
from time import monotonic, sleep

import Ice
import IceStorm

from media_provider import Spotifice, main as provider_main
from media_control import MediaFinderListenerI, find_track
from metadata import identify
from .icetest import IceTestCase

MEDIA = Path('test/media').resolve()
TOPIC = 'FinderTopic'


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class FinderTests(IceTestCase):
    def wait_until(self, predicate, timeout=5):
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            if predicate():
                return
            sleep(0.03)
        self.assertTrue(predicate(), 'Condition not reached before timeout')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='spotifice-finder-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'db').mkdir()
        port = free_port()
        (self.root / 'icebox.config').write_text(
            'IceBox.Service.IceStorm=IceStormService,37:createIceStorm --Ice.Config=icestorm.config\n')
        (self.root / 'icestorm.config').write_text(
            f'IceStorm.TopicManager.Endpoints=tcp -h 127.0.0.1 -p {port}\n'
            'IceStorm.Publish.Endpoints=tcp -h 127.0.0.1\n'
            'IceStorm.LMDB.Path=db\n')
        log = (self.root / 'icebox.log').open('w+')
        self.addCleanup(log.close)
        process = subprocess.Popen(['icebox', '--Ice.Config=icebox.config'],
                                   cwd=self.root, stdout=log, stderr=subprocess.STDOUT)

        def shutdown():
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        self.addCleanup(shutdown)
        self.manager_ref = f'IceStorm/TopicManager:tcp -h 127.0.0.1 -p {port}'
        raw = self.client_ic.stringToProxy(self.manager_ref).ice_timeout(500)
        deadline = monotonic() + 8
        while True:
            try:
                self.manager = IceStorm.TopicManagerPrx.checkedCast(raw)
                if self.manager is not None:
                    break
            except Ice.Exception:
                pass
            if process.poll() is not None or monotonic() >= deadline:
                log.seek(0)
                self.fail('IceStorm did not start:\n' + log.read())
            sleep(0.05)
        self.topic = self.manager.create(TOPIC)
        self.finder = Spotifice.MediaFinderPrx.uncheckedCast(self.topic.getPublisher())
        self.track_id = identify(MEDIA / '1s.mp3')
        self.listener = MediaFinderListenerI()
        self.listener_prx = Spotifice.MediaFinderListenerPrx.uncheckedCast(
            self.adapter.addWithUUID(self.listener))

    def start_provider(self, identity='provider1', content=MEDIA):
        port = free_port()
        props = {
            'Spotifice.MediaProviderAdapter.Endpoints': f'tcp -h 127.0.0.1 -p {port}',
            'Spotifice.MediaProvider.Content': str(content),
            'Spotifice.MediaProvider.Identity': identity,
            'IceStorm.TopicManager.Proxy': self.manager_ref,
            'Spotifice.Finder.TopicName': TOPIC,
        }
        server = self.create_server(provider_main, props)
        proxy = self.create_proxy(f'{identity}:tcp -h 127.0.0.1 -p {port}',
                                  Spotifice.MediaProviderPrx)
        self.wait_until(lambda: any(i.name == identity for i in self.topic.getSubscribers()))
        return server, proxy

    def search(self, track_id=None):
        self.finder.find_track(track_id or self.track_id, self.listener_prx)

    def test_subscribe_and_unsubscribe(self):
        server, proxy = self.start_provider()
        self.assertIn(proxy.ice_getIdentity(), self.topic.getSubscribers())
        server.shutdown()
        self.wait_until(lambda: proxy.ice_getIdentity() not in self.topic.getSubscribers())

    def test_found_returns_track_and_usable_provider(self):
        _, proxy = self.start_provider()
        self.search()
        self.assertTrue(self.listener.event.wait(5))
        track, found = self.listener.snapshot()[0]
        self.assertEqual(track.id, self.track_id)
        self.assertEqual(found.ice_getIdentity(), proxy.ice_getIdentity())
        self.assertEqual(found.get_track_info(track.id).id, track.id)

    def test_unknown_track_does_not_reply(self):
        self.start_provider()
        self.search('nonexistent-track-id')
        self.assertFalse(self.listener.event.wait(0.6))
        self.search()
        self.assertTrue(self.listener.event.wait(5))
        self.assertEqual(self.listener.snapshot()[0][0].id, self.track_id)

    def test_two_matching_providers_both_reply(self):
        self.start_provider('provider1')
        self.start_provider('provider2')
        self.search()
        self.wait_until(lambda: len(self.listener.snapshot()) >= 2)
        names = {p.ice_getIdentity().name for _, p in self.listener.snapshot()}
        self.assertEqual(names, {'provider1', 'provider2'})

    def test_only_matching_provider_replies(self):
        empty = self.root / 'empty-media'
        empty.mkdir()
        self.start_provider('provider1')
        _, other = self.start_provider('provider2', empty)
        # Una llamada directa sin resultado también debe retornar sin callback.
        other.find_track(self.track_id, self.listener_prx)
        self.assertFalse(self.listener.event.is_set())
        self.search()
        self.assertTrue(self.listener.event.wait(5))
        sleep(0.3)
        self.assertEqual([p.ice_getIdentity().name for _, p in self.listener.snapshot()],
                         ['provider1'])

    def test_invalid_listener_does_not_break_future_searches(self):
        _, proxy = self.start_provider()
        proxy.find_track(self.track_id, None)
        wrong = Spotifice.MediaFinderListenerPrx.uncheckedCast(proxy)
        proxy.find_track(self.track_id, wrong)
        self.search()
        self.assertTrue(self.listener.event.wait(5))

    def test_destroyed_listener_does_not_break_future_searches(self):
        _, proxy = self.start_provider()
        bad = self.adapter.addWithUUID(MediaFinderListenerI())
        self.adapter.remove(bad.ice_getIdentity())
        proxy.find_track(self.track_id, Spotifice.MediaFinderListenerPrx.uncheckedCast(bad))
        self.search()
        self.assertTrue(self.listener.event.wait(5))

    def test_control_search_uses_callback(self):
        self.start_provider()
        self.client_ic.getProperties().setProperty('IceStorm.TopicManager.Proxy', self.manager_ref)
        self.client_ic.getProperties().setProperty('Spotifice.MediaControlAdapter.Endpoints', 'tcp')
        result = find_track(self.client_ic, self.track_id)
        self.assertIsNotNone(result)
        track, provider = result
        self.assertEqual(track.id, self.track_id)
        self.assertEqual(provider.get_track_info(track.id).id, track.id)
