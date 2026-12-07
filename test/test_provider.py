from pathlib import Path

import Ice
from media_provider import Spotifice, main
from metadata import identify

from .icetest import IceTestCase

MEDIA = Path('test/media')


class TestProvider(IceTestCase):
    provider_port = 10000
    provider_identity = 'mediaProvider0'

    def setUp(self):
        provider_props = {
            'Spotifice.MediaProviderAdapter.Endpoints': f'tcp -p {self.provider_port}',
            'Spotifice.MediaProvider.Content': str(MEDIA),
            'Spotifice.MediaProvider.UsersFile': 'test/users-fixture.json',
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


class DummyRender(Spotifice.MediaRender):
    pass


class SecureSessionTests(TestProvider):
    def setUp(self):
        super().setUp()
        self.render = Spotifice.MediaRenderPrx.uncheckedCast(
            self.adapter.addWithUUID(DummyRender()))

    def session(self, username='user', password='secret'):
        session = self.sut.authenticate(self.render, username, password)

        def cleanup():
            try:
                session.close()
            except Ice.ObjectNotExistException:
                pass

        self.addCleanup(cleanup)
        return session

    def test_authentication(self):
        session = self.session()
        self.assertEqual(session.ice_id(), '::Spotifice::SecureStreamManager')
        info = session.get_user_info()
        self.assertEqual(info.username, 'user')
        self.assertEqual(info.fullname, 'Testing User')
        self.assertEqual(info.email, 'test.user@example.com')
        self.assertEqual(info.created_at, 1735689600)

    def test_wrong_password(self):
        with self.assertRaises(Spotifice.AuthError):
            self.sut.authenticate(self.render, 'user', 'incorrect')

    def test_unknown_user(self):
        with self.assertRaises(Spotifice.AuthError):
            self.sut.authenticate(self.render, 'unknown', 'secret')

    def test_null_render(self):
        with self.assertRaises(Spotifice.BadReference):
            self.sut.authenticate(None, 'user', 'secret')

    def test_wrong_render_type(self):
        wrong_render = Spotifice.MediaRenderPrx.uncheckedCast(self.sut)
        with self.assertRaises(Spotifice.BadReference):
            self.sut.authenticate(wrong_render, 'user', 'secret')

    def test_new_identity_per_session(self):
        first = self.session()
        second = self.session('jdoe', 'jdoe123')
        self.assertNotEqual(first.ice_getIdentity(), second.ice_getIdentity())
        self.assertEqual(second.get_user_info().username, 'jdoe')

    def test_close_destroys_session(self):
        session = self.session()
        session.close()
        with self.assertRaises(Ice.ObjectNotExistException):
            session.get_user_info()

    def test_open_stream_wrong_track(self):
        session = self.session()
        with self.assertRaises(Spotifice.TrackError) as cm:
            session.open_stream('bad-track-id')
        self.assertEqual(cm.exception.item, 'bad-track-id')
        self.assertEqual(cm.exception.reason, 'Track not found')

    def test_get_audio_chunk(self):
        session = self.session()
        session.open_stream(self.sut.get_all_tracks()[0].id)
        chunk = session.get_chunk(1024)
        self.assertEqual(len(chunk), 1024)
        self.assertTrue(chunk.startswith(b'OggS'))

    def test_get_chunk_without_stream(self):
        session = self.session()
        with self.assertRaises(Spotifice.StreamError):
            session.get_chunk(1024)

    def test_close_stream_does_not_destroy_session(self):
        session = self.session()
        session.open_stream(self.sut.get_all_tracks()[0].id)
        session.close_stream()
        session.close_stream()
        self.assertEqual(session.get_user_info().username, 'user')
        with self.assertRaises(Spotifice.StreamError):
            session.get_chunk(1024)

    def test_streams_are_independent(self):
        first, second = self.session(), self.session()
        track_id = self.sut.get_all_tracks()[0].id
        first.open_stream(track_id)
        second.open_stream(track_id)
        first.close_stream()
        self.assertTrue(second.get_chunk(1024).startswith(b'OggS'))
        with self.assertRaises(Spotifice.StreamError):
            first.get_chunk(1024)

    def test_stream_closes_at_end_of_track(self):
        session = self.session()
        session.open_stream(identify(MEDIA / '1s.mp3'))
        for _ in range(512):
            if not session.get_chunk(1024):
                break
        else:
            self.fail('Stream did not reach end of track')
        with self.assertRaises(Spotifice.StreamError):
            session.get_chunk(1024)
