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

Ice.loadSlice(f'-I{Ice.getSliceDir()} spotifice_v4.ice')
import Spotifice  # type: ignore # noqa: E402

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("MediaRender")


class MediaRenderI(Spotifice.MediaRender):
    def __init__(self, player, session_renew_secs=60):
        if session_renew_secs <= 0:
            raise ValueError('SessionRenewSecs must be positive')
        self.player = player
        self.session_renew_secs = session_renew_secs
        self.binding_lock = threading.RLock()
        self.renew_stop = threading.Event()
        self.renew_thread = None
        self.provider = None
        self.stream_manager = None
        self.current_track = None

    def ensure_player_stopped(self):
        if self.player.is_playing():
            raise Spotifice.PlayerError(reason="Already playing")

    def ensure_provider_bound(self):
        if not self.provider or not self.stream_manager:
            raise Spotifice.BadReference(reason="No MediaProvider bound")

    # --- RenderConnectivity ---

    def bind_media_provider(self, provider, secure_stream_manager, current=None):
        if provider is None or secure_stream_manager is None:
            raise Spotifice.BadReference(reason="Invalid provider or session reference")
        try:
            valid_provider = provider.ice_timeout(500).ice_isA('::Spotifice::MediaProvider')
            valid_session = (valid_provider and
                secure_stream_manager.ice_timeout(500).ice_isA(
                    '::Spotifice::SecureStreamManager') and
                provider.ice_timeout(500).is_valid_session(secure_stream_manager))
        except Ice.Exception as e:
            raise Spotifice.BadReference(reason=f"Provider or session not reachable: {e}")
        if not valid_provider or not valid_session:
            raise Spotifice.BadReference(reason="Invalid provider or session reference")

        with self.binding_lock:
            # Do not leave an old stream playing after a new binding.
            if self.player.is_playing():
                self.stop(current)
            self.provider = provider
            self.stream_manager = secure_stream_manager
        logger.info(f"Bound to MediaProvider '{id2str(provider.ice_getIdentity())}'")

    def unbind_media_provider(self, current=None):
        with self.binding_lock:
            try:
                self.stop(current)
            except Spotifice.PlayerError as e:
                logger.error(f"Unbinding despite stop failure: {e.reason}")
            self.provider = None
            self.stream_manager = None
        logger.info("Unbound MediaProvider")

    def renew_session_loop(self):
        while not self.renew_stop.wait(self.session_renew_secs):
            with self.binding_lock:
                session = self.stream_manager
            if session is None:
                continue
            try:
                session.ice_timeout(500).renew()
            except Ice.ObjectNotExistException:
                with self.binding_lock:
                    # Do not unbind a new session if an old one failed.
                    if self.stream_manager == session:
                        logger.warning("Session expired or closed")
                        self.unbind_media_provider()
            except Ice.Exception as e:
                logger.warning(f"Could not renew session: {e}")

    def start_session_renewal(self):
        self.renew_thread = threading.Thread(
            target=self.renew_session_loop, daemon=True)
        self.renew_thread.start()

    def stop_session_renewal(self):
        self.renew_stop.set()
        if self.renew_thread is not None:
            self.renew_thread.join()


    # --- ContentManager ---

    def load_track(self, track_id, current=None):
        self.ensure_provider_bound()

        try:
            with self.keep_playing_state(current):
                self.current_track = self.provider.get_track_info(track_id)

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

    def play(self, current=None):
        assert current, "remote invocation required"

        self.ensure_provider_bound()

        if not self.current_track:
            raise Spotifice.TrackError(reason="No track loaded")

        self.ensure_player_stopped()

        try:
            self.stream_manager.open_stream(self.current_track.id)
        except Ice.LocalException as e:
            raise Spotifice.StreamError(reason=f"Stream setup failed: {e}")

        self.player.play(self.chunk_reader())
        if not self.player.confirm_play_starts():
            raise Spotifice.PlayerError(reason="Failed to confirm playback")

    def chunk_reader(self):
        session = self.stream_manager

        def read_chunk(chunk_size):
            try:
                return session.get_chunk(chunk_size)
            except Spotifice.IOError as e:
                logger.error(f"Playback of track '{e.item}' aborted: {e.reason}")
            except Ice.Exception as e:
                logger.critical(e)

        return read_chunk

    def stop(self, current=None):
        if self.stream_manager:
            try:
                self.stream_manager.close_stream()
            except Ice.Exception as e:
                logger.warning(f"Could not close remote stream: {e}")

        if not self.player.stop():
            raise Spotifice.PlayerError(reason="Failed to confirm stop")

        logger.info("Stopped")


def shutdown_on_interrupt(ic):
    def shutdown(*_):
        ic.shutdown()

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGINT,  shutdown)
        signal.signal(signal.SIGTERM, shutdown)


def main(ic, player):
    shutdown_on_interrupt(ic)

    properties = ic.getProperties()
    session_renew_secs = float(properties.getPropertyWithDefault(
        'Spotifice.MediaRender.SessionRenewSecs', '60'))
    servant = MediaRenderI(player, session_renew_secs)
    identity = properties.getPropertyWithDefault(
        'Spotifice.MediaRender.Identity',  str(uuid.uuid1()))

    adapter = ic.createObjectAdapter('Spotifice.MediaRenderAdapter')
    proxy = adapter.add(servant, ic.stringToIdentity(identity))
    logger.info(f"MediaRender: {proxy}")

    adapter.activate()
    servant.start_session_renewal()
    try:
        while not ic.isShutdown():
            sleep(0.5)
    finally:
        servant.stop_session_renewal()

    logger.info("Server shutdown.")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: media_render.py --Ice.Config=<config-file>")

    with Ice.initialize(sys.argv) as communicator, GstPlayer() as player:
        main(communicator, player)
