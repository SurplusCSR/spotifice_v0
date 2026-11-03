from pathlib import Path

import Ice
from media_provider import Spotifice, main
from metadata import identify
from datetime import datetime

from .icetest import IceTestCase

MEDIA = Path('test/media')
PLAYLISTS = Path('test/playlists')


class TestProvider(IceTestCase):
    provider_port = 10000
    provider_identity = 'mediaProvider0'

    def setUp(self):
        provider_props = {
            'Spotifice.MediaProviderAdapter.Endpoints': f'tcp -p {self.provider_port}',
            'Spotifice.MediaProvider.Content': str(MEDIA),
            'Spotifice.MediaProvider.Playlists': str(PLAYLISTS),
            'Spotifice.MediaProvider.Identity': self.provider_identity

        }
        provider_strprx = f'{self.provider_identity}:tcp -p {self.provider_port} -t 500'
        self.create_server(main, provider_props)
        self.sut = self.create_proxy(provider_strprx, Spotifice.MediaProviderPrx)


class MusicLibraryTestsBase(TestProvider):
    def test_get_all_tracks(self):
        tracks = self.sut.get_all_tracks()
        self.assertEqual(len(tracks), 4)
        self.assertEqual(tracks[0].title, '1s')

    def test_get_track_info(self):
        track = self.sut.get_track_info(identify(MEDIA / '1s.mp3'))
        self.assertEqual(track.title, '1s')

    def test_track_id_does_not_depend_on_the_filename(self):
        track = self.sut.get_track_info(identify(MEDIA / '1s.mp3'))

        self.assertNotIn('1s', track.id)
        self.assertNotIn('.mp3', track.id)

    def test_get_track_info_wrong_track(self):
        with self.assertRaises(Spotifice.TrackError) as cm:
            self.sut.get_track_info('bad-track-id')

        self.assertEqual(cm.exception.item, 'bad-track-id')
        self.assertEqual(cm.exception.reason, 'Track not found')


class StreamManagerTestsBase(TestProvider):
    def test_open_stream_wrong_track(self):
        track_id = 'bad-track-id'
        render_id = self.client_ic.stringToIdentity('bad-render-id')

        with self.assertRaises(Spotifice.TrackError) as cm:
            self.sut.open_stream(render_id, track_id)

        self.assertEqual(cm.exception.item, 'bad-track-id')
        self.assertEqual(cm.exception.reason, 'Track not found')

    def test_get_audio_chunk(self):
        track_id = self.sut.get_all_tracks()[0].id
        render_id = Ice.Identity(name='fake-render-id')


        self.sut.open_stream(render_id, track_id)
        chunk = self.sut.get_chunk(render_id, 1024)

        self.assertEqual(len(chunk), 1024)
        self.assertTrue(chunk.startswith(b'OggS'))

class PlaylistManagerTestsBase(TestProvider):
    def test_get_all_playlists(self):
        playlists = self.sut.get_all_playlists()

        self.assertGreater(len(playlists), 0)

    def test_get_playlist_wrong_id(self):
        with self.assertRaises(Spotifice.PlaylistError) as cm:
            self.sut.get_playlist("playlist-does-not-exist")

        self.assertEqual(cm.exception.item, "playlist-does-not-exist")
        self.assertEqual(cm.exception.reason, "Playlist not found")

    def test_get_playlist(self):
        playlists = self.sut.get_all_playlists()

        playlist = self.sut.get_playlist(playlists[0].id)

        self.assertEqual(
            playlist.id,
            playlists[0].id
        )

    def test_invalid_track_ids_are_discarded(self):
            playlist = self.sut.get_playlist("test-playlist")

            self.assertEqual(
                playlist.track_ids,
                [
                    "453a4eb54b0a4250",
                    "55d35f150a852cd6",
                    "64bf043f26bb74e0"
                ]
            )

    def test_playlist_created_at_is_converted(self):
        playlist = self.sut.get_playlist("test-playlist")

        expected = int(
            datetime.strptime(
                "25-05-2011",
                "%d-%m-%Y"
            ).timestamp()
        )

        self.assertEqual(playlist.created_at, expected)

    def test_invalid_playlist_file_is_discarded(self):
        playlists = self.sut.get_all_playlists()
        playlist_ids = [playlist.id for playlist in playlists]

        self.assertEqual(
            sorted(playlist_ids),
            ["empty-playlist", "test-playlist"]
        )

class StreamManagerNoAuthBase(TestProvider):
    def test_get_audio_chunk_not_started_stream(self):
        render_id = Ice.Identity(name='missing-render-id')

        with self.assertRaises(Spotifice.StreamError) as cm:
            self.sut.get_chunk(render_id, 1024)

        self.assertEqual(cm.exception.item, 'missing-render-id')
        self.assertEqual(cm.exception.reason, 'No open stream for render')

    def test_open_stream_wrong_render(self):
        tracks = self.sut.get_all_tracks()
        track_id = tracks[0].id
        render_id = Ice.Identity(name='')

        with self.assertRaises(Spotifice.BadIdentity) as cm:
            self.sut.open_stream(render_id, track_id)

        self.assertEqual(cm.exception.item, '')
        self.assertEqual(cm.exception.reason, 'Invalid render identity')

class PlaylistMissingDirectoryTests(IceTestCase):
    provider_port = 10002
    provider_identity = 'mediaProviderMissingPlaylists'

    def setUp(self):
        provider_props = {
            'Spotifice.MediaProviderAdapter.Endpoints': f'tcp -p {self.provider_port}',
            'Spotifice.MediaProvider.Content': str(MEDIA),
            'Spotifice.MediaProvider.Playlists': 'test/playlists-does-not-exist',
            'Spotifice.MediaProvider.Identity': self.provider_identity
        }

        provider_strprx = f'{self.provider_identity}:tcp -p {self.provider_port} -t 500'

        self.create_server(main, provider_props)
        self.sut = self.create_proxy(
            provider_strprx,
            Spotifice.MediaProviderPrx
        )

    def test_missing_playlist_directory_means_no_playlists(self):
        playlists = self.sut.get_all_playlists()

        self.assertEqual(len(playlists), 0)
