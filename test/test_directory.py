import shutil
import socket
import subprocess
import tempfile
import threading
from pathlib import Path
from time import monotonic, sleep

import Ice
import IceStorm

from media_provider import Spotifice, main as provider_main
from media_render import main as render_main
from media_directory import main as directory_main
from media_control import wait_for_servers
from gst_player import GstPlayer
from metadata import identify
from .icetest import IceTestCase

MEDIA = Path('test/media').resolve()
TOPIC = 'DiscoveryTopic'


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class DirectoryTests(IceTestCase):
    def wait_until(self, predicate, timeout=5):
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            if predicate():
                return
            sleep(0.03)
        self.assertTrue(predicate(), 'Condition not reached before timeout')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='spotifice-directory-')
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
        self.publisher = Spotifice.AnnounceListenerPrx.uncheckedCast(
            self.topic.getPublisher())

    def discovery_props(self):
        return {
            'IceStorm.TopicManager.Proxy': self.manager_ref,
            'Spotifice.Discovery.TopicName': TOPIC,
            'Spotifice.Discovery.AnnounceIntervalSecs': '0.2',
        }

    def start_directory(self):
        port = free_port()
        props = dict(self.discovery_props(), **{
            'Spotifice.MediaDirectoryAdapter.Endpoints': f'tcp -h 127.0.0.1 -p {port}',
            'Spotifice.MediaDirectory.Identity': 'directory',
        })
        server = self.create_server(directory_main, props)
        proxy = self.create_proxy(f'directory:tcp -h 127.0.0.1 -p {port}',
                                  Spotifice.MediaDirectoryPrx)
        self.wait_until(lambda: proxy.ice_getIdentity() in self.topic.getSubscribers())
        return server, proxy

    def start_provider(self, identity='provider1'):
        port = free_port()
        props = dict(self.discovery_props(), **{
            'Spotifice.MediaProviderAdapter.Endpoints': f'tcp -h 127.0.0.1 -p {port}',
            'Spotifice.MediaProvider.Content': str(MEDIA),
            'Spotifice.MediaProvider.Identity': identity,
        })
        server = self.create_server(provider_main, props)
        proxy = self.create_proxy(f'{identity}:tcp -h 127.0.0.1 -p {port}',
                                  Spotifice.MediaProviderPrx)
        return server, proxy

    def start_render(self, identity='render1'):
        port = free_port()
        player = GstPlayer()
        player.start()
        self.addCleanup(player.shutdown)
        props = dict(self.discovery_props(), **{
            'Spotifice.MediaRenderAdapter.Endpoints': f'tcp -h 127.0.0.1 -p {port}',
            'Spotifice.MediaRender.Identity': identity,
        })
        server = self.create_server(render_main, props, player)
        proxy = self.create_proxy(f'{identity}:tcp -h 127.0.0.1 -p {port}',
                                  Spotifice.MediaRenderPrx)
        return server, proxy

    def test_subscribe_and_unsubscribe(self):
        server, directory = self.start_directory()
        identity = directory.ice_getIdentity()
        self.assertIn(identity, self.topic.getSubscribers())
        server.shutdown()
        self.wait_until(lambda: identity not in self.topic.getSubscribers())

    def test_announcements_periodic_and_shutdown(self):
        listener = RecordingListener()
        proxy = self.adapter.addWithUUID(listener)
        self.topic.subscribeAndGetPublisher({}, proxy)
        self.addCleanup(self.topic.unsubscribe, proxy)
        provider_server, provider = self.start_provider()
        render_server, render = self.start_render()
        names = [provider.ice_getIdentity().name, render.ice_getIdentity().name]
        self.wait_until(lambda: all(listener.count('up', n) >= 2 for n in names))
        provider_server.shutdown()
        render_server.shutdown()
        self.wait_until(lambda: all(listener.count('down', n) >= 1 for n in names))
        self.assertTrue(all(listener.count('down', n) == 1 for n in names))

    def test_late_directory_and_no_duplicates(self):
        _, provider = self.start_provider()
        _, render = self.start_render()
        _, directory = self.start_directory()
        providers, renders = wait_for_servers(directory, timeout=5)
        self.assertEqual(len(providers), 1)
        self.assertEqual(len(renders), 1)
        self.assertEqual(providers[0].ice_getIdentity(), provider.ice_getIdentity())
        self.assertEqual(renders[0].ice_getIdentity(), render.ice_getIdentity())
        # Deliver explicit duplicate announcements through the directory itself.
        directory.server_up(provider)
        directory.server_up(render)
        self.assertEqual(len(directory.get_media_providers()), 1)
        self.assertEqual(len(directory.get_media_renders()), 1)
        self.assertTrue(providers[0].get_all_tracks())

    def test_provider_and_render_removed_on_shutdown(self):
        _, directory = self.start_directory()
        provider_server, _ = self.start_provider()
        render_server, _ = self.start_render()
        self.wait_until(lambda: directory.get_media_providers() and directory.get_media_renders())
        provider_server.shutdown()
        self.wait_until(lambda: not directory.get_media_providers())
        self.assertEqual(len(directory.get_media_renders()), 1)
        render_server.shutdown()
        self.wait_until(lambda: not directory.get_media_renders())

    def test_two_providers_independent(self):
        _, directory = self.start_directory()
        first, _ = self.start_provider('provider1')
        _, second = self.start_provider('provider2')
        self.wait_until(lambda: len(directory.get_media_providers()) == 2)
        first.shutdown()
        self.wait_until(lambda: len(directory.get_media_providers()) == 1)
        self.assertEqual(directory.get_media_providers()[0].ice_getIdentity(),
                         second.ice_getIdentity())

    def test_ignore_invalid_and_unknown_announcements(self):
        _, directory = self.start_directory()
        directory.server_up(None)
        directory.server_up(directory)
        unreachable = self.client_ic.stringToProxy(
            f'unknown:tcp -h 127.0.0.1 -p {free_port()}')
        directory.server_up(unreachable)
        directory.server_down(unreachable)
        directory.server_down(None)
        self.assertEqual(directory.get_media_providers(), [])
        self.assertEqual(directory.get_media_renders(), [])
        self.start_provider()
        self.wait_until(lambda: len(directory.get_media_providers()) == 1)

    def test_wait_for_servers_times_out(self):
        _, directory = self.start_directory()
        self.assertEqual(wait_for_servers(directory, timeout=0.2, interval=0.05), ([], []))

    def test_discovered_objects_can_play(self):
        _, directory = self.start_directory()
        self.start_provider()
        self.start_render()
        providers, renders = wait_for_servers(directory, timeout=5)
        self.assertTrue(providers and renders)
        provider, render = providers[0], renders[0]
        track = provider.get_all_tracks()[0]
        render.bind_media_provider(provider)
        render.load_track(track.id)
        render.play()
        self.assertEqual(render.get_current_track().id, track.id)
        render.stop()


class RecordingListener(Spotifice.AnnounceListener):
    def __init__(self):
        self.events = []
        self.lock = threading.Lock()

    def record(self, action, proxy):
        with self.lock:
            self.events.append((action, proxy.ice_getIdentity().name))

    def server_up(self, proxy, current=None):
        self.record('up', proxy)

    def server_down(self, proxy, current=None):
        self.record('down', proxy)

    def count(self, action, name):
        with self.lock:
            return self.events.count((action, name))
