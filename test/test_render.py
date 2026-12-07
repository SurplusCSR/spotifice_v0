from pathlib import Path
from time import monotonic, sleep

import Ice

from media_provider import main as provider_main
from media_render import Spotifice
from media_render import main as render_main
from metadata import identify

from gst_player import GstPlayer

from .icetest import IceTestCase

MEDIA = Path('test/media')


class TestRender(IceTestCase):
    provider_port = 10000
    provider_identity = 'mediaProvider0'
    render_port = 10001
    render_identity = 'mediaRender0'
    session_timeout = 300
    session_renew_secs = 60

    def setUp(self):
        provider_props = {
            'Spotifice.MediaProviderAdapter.Endpoints': f'tcp -p {self.provider_port}',
            'Spotifice.MediaProvider.Content': str(MEDIA),
            'Spotifice.MediaProvider.UsersFile': 'test/users-fixture.json',
            'Spotifice.MediaProvider.SessionTimeoutSecs': str(self.session_timeout),
            'Spotifice.MediaProvider.Identity': self.provider_identity
        }
        provider_strprx = f'{self.provider_identity}:tcp -p {self.provider_port} -t 500'
        self.create_server(provider_main, provider_props)

        player = GstPlayer()
        player.start()
        self.addCleanup(player.shutdown)

        render_props = {
            'Spotifice.MediaRenderAdapter.Endpoints': f'tcp -p {self.render_port}',
            'Spotifice.MediaRender.Identity': self.render_identity,
            'Spotifice.MediaRender.SessionRenewSecs': str(self.session_renew_secs)
        }
        render_strprx = f'{self.render_identity}:tcp -p {self.render_port} -t 500'
        self.create_server(render_main, render_props, player)

        self.provider = self.create_proxy(provider_strprx, Spotifice.MediaProviderPrx)
        self.music_lib = self.provider
        self.stream_mngr = None
        self.sut = self.create_proxy(render_strprx, Spotifice.MediaRenderPrx)

    def bind(self):
        self.stream_mngr = self.provider.authenticate(self.sut, 'user', 'secret')
        self.addCleanup(self.close_session)
        self.sut.bind_media_provider(self.provider, self.stream_mngr)
        self.addCleanup(self.sut.unbind_media_provider)

    def close_session(self):
        try:
            self.stream_mngr.close()
        except Ice.ObjectNotExistException:
            pass


class PlaybackTestsBase(TestRender):
    def test_id(self):
        self.assertEqual(self.sut.ice_id(), '::Spotifice::MediaRender')

    def test_stop_is_idempotent(self):
        self.sut.stop()
        self.sut.stop()

    def test_play_unbound_provider(self):
        with self.assertRaises(Spotifice.BadReference) as cm:
            self.sut.play()

        self.assertEqual(cm.exception.reason, "No MediaProvider bound")

    def test_play_unloaded_track(self):
        self.bind()

        with self.assertRaises(Spotifice.TrackError) as cm:
            self.sut.play()

        self.assertEqual(cm.exception.reason, "No track loaded")

    def test_normal_play(self):
        self.bind()
        self.sut.load_track(identify(MEDIA / '2s.mp3'))

        self.sut.play()

    def test_can_not_play_if_player_busy(self):
        self.bind()
        self.sut.load_track(identify(MEDIA / '2s.mp3'))

        self.sut.play()

        with self.assertRaises(Spotifice.PlayerError) as cm:
            self.sut.play()

        self.assertEqual(cm.exception.reason, "Already playing")

    def test_load_track_while_playing(self):
        self.bind()
        self.sut.load_track(identify(MEDIA / '4s.mp3'))
        self.sut.play()

        self.sut.load_track(identify(MEDIA / '2s.mp3'))

        self.assertEqual(self.sut.get_current_track().id, identify(MEDIA / '2s.mp3'))


class SessionBindingTests(TestRender):
    def test_bind_null_session(self):
        with self.assertRaises(Spotifice.BadReference):
            self.sut.bind_media_provider(self.provider, None)

    def test_bind_null_provider(self):
        session = self.provider.authenticate(self.sut, 'user', 'secret')
        self.addCleanup(session.close)
        with self.assertRaises(Spotifice.BadReference):
            self.sut.bind_media_provider(None, session)

    def test_bind_closed_session(self):
        session = self.provider.authenticate(self.sut, 'user', 'secret')
        session.close()
        with self.assertRaises(Spotifice.BadReference):
            self.sut.bind_media_provider(self.provider, session)

    def test_unbind_removes_provider_and_stops(self):
        self.bind()
        self.sut.load_track(identify(MEDIA / '4s.mp3'))
        self.sut.play()
        self.sut.unbind_media_provider()
        with self.assertRaises(Spotifice.BadReference):
            self.sut.play()
        with self.assertRaises(Spotifice.StreamError):
            self.stream_mngr.get_chunk(1024)


class RenderLeaseTests(TestRender):
    session_timeout = 1
    session_renew_secs = 0.2

    def wait_until(self, predicate, timeout=3):
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            if predicate():
                return
            sleep(0.03)
        self.assertTrue(predicate(), 'Condition not reached before timeout')

    def test_bound_stopped_render_renews_session(self):
        self.bind()
        sleep(1.7 * self.session_timeout)
        self.assertTrue(self.provider.is_valid_session(self.stream_mngr))

    def test_unbound_render_no_longer_renews_session(self):
        self.bind()
        self.sut.unbind_media_provider()
        self.wait_until(lambda: not self.provider.is_valid_session(self.stream_mngr))

    def test_render_unbinds_when_session_is_destroyed(self):
        self.bind()
        self.stream_mngr.close()

        def unbound():
            try:
                self.sut.load_track(identify(MEDIA / '2s.mp3'))
            except Spotifice.BadReference:
                return True
            return False

        self.wait_until(unbound)
