from pathlib import Path

from media_provider import main as provider_main
from media_render import Spotifice
from media_render import main as render_main
from metadata import identify
from time import monotonic, sleep

from gst_player import GstPlayer

from .icetest import IceTestCase

MEDIA = Path('test/media')
PLAYLISTS = Path('test/playlists')


class TestRender(IceTestCase):
    provider_port = 10000
    provider_identity = 'mediaProvider0'
    render_port = 10001
    render_identity = 'mediaRender0'

    def setUp(self):
        provider_props = {
            'Spotifice.MediaProviderAdapter.Endpoints': f'tcp -p {self.provider_port}',
            'Spotifice.MediaProvider.Content': str(MEDIA),
            'Spotifice.MediaProvider.Playlists': str(PLAYLISTS),
            'Spotifice.MediaProvider.Identity': self.provider_identity

        }
        provider_strprx = f'{self.provider_identity}:tcp -p {self.provider_port} -t 500'
        self.create_server(provider_main, provider_props)

        player = GstPlayer()
        player.start()
        self.addCleanup(player.shutdown)

        render_props = {
            'Spotifice.MediaRenderAdapter.Endpoints': f'tcp -p {self.render_port}',
            'Spotifice.MediaRender.Identity': self.render_identity
        }
        render_strprx = f'{self.render_identity}:tcp -p {self.render_port} -t 500'
        self.create_server(render_main, render_props, player)

        self.provider = self.create_proxy(provider_strprx, Spotifice.MediaProviderPrx)
        self.music_lib = self.stream_mngr = self.provider
        self.sut = self.create_proxy(render_strprx, Spotifice.MediaRenderPrx)

    def bind(self):
        self.sut.bind_media_provider(self.provider)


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

    def test_load_playlist(self):
        self.bind()

        self.sut.load_playlist("test-playlist")

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '1s.mp3')
        )

    def test_next_track_in_playlist(self):
        self.bind()
        self.sut.load_playlist("test-playlist")

        self.sut.next()

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '2s.mp3')
        )

    def test_previous_track_in_playlist(self):
        self.bind()
        self.sut.load_playlist("test-playlist")

        self.sut.next()
        self.sut.previous()

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '1s.mp3')
        )

    def test_repeat_playlist(self):
        self.bind()
        self.sut.load_playlist("test-playlist")

        self.sut.next()
        self.sut.next()

        self.sut.set_repeat(True)
        self.sut.next()

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '1s.mp3')
        )

    def test_next_on_last_track_without_repeat_does_nothing(self):
        self.bind()
        self.sut.load_playlist("test-playlist")

        self.sut.next()
        self.sut.next()
        self.sut.next()

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '4s.mp3')
        )

    def test_previous_on_first_track_does_nothing_even_with_repeat(self):
        self.bind()
        self.sut.load_playlist("test-playlist")
        self.sut.set_repeat(True)

        self.sut.previous()

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '1s.mp3')
        )

    def test_load_track_discards_playlist(self):
        self.bind()
        self.sut.load_playlist("test-playlist")

        self.sut.load_track(identify(MEDIA / '4s.mp3'))
        self.sut.next()

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '4s.mp3')
        )

    def test_bind_media_provider_discards_playlist(self):
        self.bind()
        self.sut.load_playlist("test-playlist")

        self.bind()
        self.sut.next()

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '1s.mp3')
        )

    def test_unbind_media_provider_discards_playlist(self):
        self.bind()
        self.sut.load_playlist("test-playlist")

        self.sut.unbind_media_provider()
        self.bind()

        self.sut.next()

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '1s.mp3')
        )

    def test_load_playlist_wrong_id_keeps_current_track(self):
        self.bind()
        self.sut.load_track(identify(MEDIA / '2s.mp3'))

        with self.assertRaises(Spotifice.PlaylistError):
            self.sut.load_playlist("playlist-does-not-exist")

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '2s.mp3')
        )

    def test_load_empty_playlist_keeps_current_track(self):
        self.bind()
        self.sut.load_track(identify(MEDIA / '2s.mp3'))

        with self.assertRaises(Spotifice.PlaylistError):
            self.sut.load_playlist("empty-playlist")

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '2s.mp3')
        )

    def test_automatically_plays_next_track(self):
        self.bind()
        self.sut.load_playlist("test-playlist")
        self.sut.play()

        # Esperamos a que 1s termine y se cargue 2s automáticamente.
        deadline = monotonic() + 3

        while monotonic() < deadline:
            if self.sut.get_current_track().id == identify(MEDIA / '2s.mp3'):
                break
            sleep(0.1)

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '2s.mp3')
        )

        # Para demostrar que 2s realmente está reproduciéndose,
        # esperamos a que termine y avance automáticamente a 4s.
        deadline = monotonic() + 4

        while monotonic() < deadline:
            if self.sut.get_current_track().id == identify(MEDIA / '4s.mp3'):
                break
            sleep(0.1)

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '4s.mp3')
        )

    def test_last_track_stops_when_exhausted_without_repeat(self):
        self.bind()
        self.sut.load_playlist("test-playlist")

        self.sut.next()
        self.sut.next()
        self.sut.play()

        sleep(5)

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '4s.mp3')
        )

        self.sut.play()

    def test_last_track_repeats_automatically(self):
        self.bind()
        self.sut.load_playlist("test-playlist")

        self.sut.next()
        self.sut.next()
        self.sut.set_repeat(True)
        self.sut.play()

        # Esperamos a que la última pista termine y vuelva a la primera.
        deadline = monotonic() + 6

        while monotonic() < deadline:
            if self.sut.get_current_track().id == identify(MEDIA / '1s.mp3'):
                break
            sleep(0.1)

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '1s.mp3')
        )

        # Si realmente sigue reproduciendo automáticamente,
        # después de 1s.mp3 debería avanzar también a 2s.mp3.
        deadline = monotonic() + 4

        while monotonic() < deadline:
            if self.sut.get_current_track().id == identify(MEDIA / '2s.mp3'):
                break
            sleep(0.1)

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '2s.mp3')
        )

    def test_load_playlist_while_playing_keeps_playing(self):
        self.bind()
        self.sut.load_track(identify(MEDIA / '4s.mp3'))
        self.sut.play()

        self.sut.load_playlist("test-playlist")

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '1s.mp3')
        )

        with self.assertRaises(Spotifice.PlayerError):
            self.sut.play()

    def test_next_while_playing_keeps_playing(self):
        self.bind()
        self.sut.load_playlist("test-playlist")
        self.sut.play()

        self.sut.next()

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '2s.mp3')
        )

        with self.assertRaises(Spotifice.PlayerError):
            self.sut.play()

    def test_previous_while_playing_keeps_playing(self):
        self.bind()
        self.sut.load_playlist("test-playlist")

        self.sut.next()
        self.sut.play()

        self.sut.previous()

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '1s.mp3')
        )

        with self.assertRaises(Spotifice.PlayerError):
            self.sut.play()

    def test_next_and_previous_without_playlist_do_nothing(self):
        self.bind()
        self.sut.load_track(identify(MEDIA / '2s.mp3'))

        self.sut.next()
        self.sut.previous()

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '2s.mp3')
        )


    def test_repeat_can_be_enabled_before_loading_playlist(self):
        self.bind()

        self.sut.set_repeat(True)
        self.sut.load_playlist("test-playlist")

        self.sut.next()
        self.sut.next()
        self.sut.next()

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '1s.mp3')
        )


    def test_repeat_can_be_disabled(self):
        self.bind()
        self.sut.load_playlist("test-playlist")

        self.sut.set_repeat(True)
        self.sut.set_repeat(False)

        self.sut.next()
        self.sut.next()
        self.sut.next()

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '4s.mp3')
        )


    def test_load_playlist_while_stopped_keeps_stopped(self):
        self.bind()

        self.sut.load_playlist("test-playlist")

        self.sut.play()

    def test_next_while_stopped_keeps_stopped(self):
        self.bind()
        self.sut.load_playlist("test-playlist")

        self.sut.next()

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '2s.mp3')
        )

        self.sut.play()

    def test_previous_while_stopped_keeps_stopped(self):
        self.bind()
        self.sut.load_playlist("test-playlist")

        self.sut.next()
        self.sut.previous()

        self.assertEqual(
            self.sut.get_current_track().id,
            identify(MEDIA / '1s.mp3')
        )

        self.sut.play()

    def test_unbind_media_provider_stops_playback(self):
        self.bind()
        self.sut.load_track(identify(MEDIA / '4s.mp3'))
        self.sut.play()

        self.sut.unbind_media_provider()
        self.bind()

        self.sut.play()