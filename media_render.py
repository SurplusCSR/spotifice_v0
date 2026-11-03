#!/usr/bin/env python3

import logging
import signal
import sys
import threading
import uuid
from contextlib import contextmanager
from time import sleep

import Ice
from Ice import identityToString as id2str

from gst_player import GstPlayer

Ice.loadSlice(f'-I{Ice.getSliceDir()} spotifice_v2.ice')
import Spotifice  # type: ignore # noqa: E402

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("MediaRender")


class MediaRenderI(Spotifice.MediaRender):
    def __init__(self, player):
        self.player = player
        self.provider = None
        self.current_track = None
        self.current_playlist = None
        self.current_playlist_index = None
        self.repeat = False

    def ensure_player_stopped(self):
        if self.player.is_playing():
            raise Spotifice.PlayerError(reason="Already playing")

    def ensure_provider_bound(self):
        if not self.provider:
            raise Spotifice.BadReference(reason="No MediaProvider bound")

    # --- RenderConnectivity ---

    def bind_media_provider(self, media_provider, current=None):
        try:
            proxy = media_provider.ice_timeout(500)
            proxy.ice_ping()
        except Ice.ConnectionRefusedException as e:
            raise Spotifice.BadReference(reason=f"MediaProvider not reachable: {e}")

        self.provider = media_provider
        self.current_playlist = None
        self.current_playlist_index = None

        logger.info(f"Bound to MediaProvider '{id2str(media_provider.ice_getIdentity())}'")

    def unbind_media_provider(self, current=None):
        try:
            self.stop(current)
        except Spotifice.PlayerError as e:
            logger.error(f"Unbinding despite stop failure: {e.reason}")

        self.current_playlist = None
        self.current_playlist_index = None
        self.provider = None
        logger.info("Unbound MediaProvider")

    # --- ContentManager ---

    def load_playlist(self, playlist_id, current=None):
        self.ensure_provider_bound()

        playlist = self.provider.get_playlist(playlist_id)

        if not playlist.track_ids:
            raise Spotifice.PlaylistError(
                playlist_id,
                "Playlist is empty"
            )

        first_track = self.provider.get_track_info(
            playlist.track_ids[0]
        )

        with self.keep_playing_state(current):
            self.current_playlist = playlist
            self.current_playlist_index = 0
            self.current_track = first_track

        logger.info(
            f"Current playlist set to: {self.current_playlist.name}"
        )

    def load_track(self, track_id, current=None):
        self.ensure_provider_bound()

        try:
            with self.keep_playing_state(current):
                self.current_track = self.provider.get_track_info(track_id)
                self.current_playlist = None
                self.current_playlist_index = None

            logger.info(f"Current track set to: {self.current_track.title}")

        except Spotifice.TrackError as e:
            logger.error(f"Error setting track: {e.reason}")
            raise

    def get_current_track(self, current=None):
        return self.current_track

    # --- PlaybackController ---

    @contextmanager
    def keep_playing_state(self, current):
        playing = self.player.is_playing()
        if playing:
            self.stop(current)
        try:
            yield
        finally:
            if playing:
                self.play(current)

    def set_repeat(self, enabled, current=None):
        self.repeat = enabled

    def play(self, current=None):
        assert current, "remote invocation required"

        self.ensure_provider_bound()

        if not self.current_track:
            raise Spotifice.TrackError(reason="No track loaded")

        self.ensure_player_stopped()

        try:
            self.provider.open_stream(current.id, self.current_track.id)
        except Spotifice.BadIdentity as e:
            logger.error(f"Error starting stream: {e.reason}")
            raise Spotifice.StreamError(reason="Strean setup failed")

        self.player.play(
            self.chunk_reader(current.id),
            lambda: self.on_track_exhausted(current.id)
        )

        if not self.player.confirm_play_starts():
            raise Spotifice.PlayerError(reason="Failed to confirm playback")

    def chunk_reader(self, render_id):
        provider = self.provider

        def read_chunk(chunk_size):
            try:
                return provider.get_chunk(render_id, chunk_size)
            except Spotifice.IOError as e:
                logger.error(f"Playback of track '{e.item}' aborted: {e.reason}")
            except Ice.Exception as e:
                logger.critical(e)

        return read_chunk

    def on_track_exhausted(self, render_id):
        if self.provider:
            self.provider.close_stream(render_id)

        if self.current_playlist is None:
            return

        next_index = self.current_playlist_index + 1

        if next_index >= len(self.current_playlist.track_ids):
            if not self.repeat:
                return

            next_index = 0

        track_id = self.current_playlist.track_ids[next_index]
        self.current_track = self.provider.get_track_info(track_id)
        self.current_playlist_index = next_index

        self.provider.open_stream(
            render_id,
            self.current_track.id
        )

        self.player.play(
            self.chunk_reader(render_id),
            lambda: self.on_track_exhausted(render_id)
        )

        if not self.player.confirm_play_starts():
            raise Spotifice.PlayerError(
                reason="Failed to confirm playback"
            )

    def stop(self, current=None):
        if self.provider and current:
            self.provider.close_stream(current.id)

        if not self.player.stop():
            raise Spotifice.PlayerError(reason="Failed to confirm stop")

        logger.info("Stopped")

    def next(self, current=None):
        if self.current_playlist is None:
            return

        next_index = self.current_playlist_index + 1

        if next_index >= len(self.current_playlist.track_ids):
            if not self.repeat:
                return

            next_index = 0

        track_id = self.current_playlist.track_ids[next_index]
        next_track = self.provider.get_track_info(track_id)

        with self.keep_playing_state(current):
            self.current_playlist_index = next_index
            self.current_track = next_track

    def previous(self, current=None):
        if self.current_playlist is None:
            return

        if self.current_playlist_index == 0:
            return

        previous_index = self.current_playlist_index - 1

        track_id = self.current_playlist.track_ids[previous_index]
        previous_track = self.provider.get_track_info(track_id)

        with self.keep_playing_state(current):
            self.current_playlist_index = previous_index
            self.current_track = previous_track


def shutdown_on_interrupt(ic):
    def shutdown(*_):
        ic.shutdown()

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGINT,  shutdown)
        signal.signal(signal.SIGTERM, shutdown)


def main(ic, player):
    shutdown_on_interrupt(ic)

    servant = MediaRenderI(player)

    properties = ic.getProperties()
    identity = properties.getPropertyWithDefault(
        'Spotifice.MediaRender.Identity',  str(uuid.uuid1()))

    adapter = ic.createObjectAdapter('Spotifice.MediaRenderAdapter')
    proxy = adapter.add(servant, ic.stringToIdentity(identity))
    logger.info(f"MediaRender: {proxy}")

    adapter.activate()
    while not ic.isShutdown():
        sleep(0.5)

    logger.info("Server shutdown.")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: media_render.py --Ice.Config=<config-file>")

    with Ice.initialize(sys.argv) as communicator, GstPlayer() as player:
        main(communicator, player)
