#!/usr/bin/env python3

import hashlib
import json
import logging
import secrets
import signal
import sys
import threading
import uuid
from collections import namedtuple
from datetime import datetime
from pathlib import Path
from time import sleep

import Ice
from Ice import identityToString as id2str

import metadata
from gst_transcoder import GstTranscoder

Ice.loadSlice(f'-I{Ice.getSliceDir()} spotifice_v3.ice')
import Spotifice  # type: ignore # noqa: E402

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("MediaProvider")

LocalTrack = namedtuple('LocalTrack', 'info path')


class StreamedFile:
    def __init__(self, track_info, filepath):
        self.track = track_info

        try:
            self.transcoder = GstTranscoder(filepath)
        except Exception as e:
            raise Spotifice.IOError(track_info.id, f"Error opening media file: {e}")

    def read(self, size):
        return self.transcoder.read(size)

    def close(self):
        try:
            self.transcoder.close()
        except Exception as e:
            logger.error(f"Error closing file for track '{self.track.id}': {e}")

    def __repr__(self):
        return f"<StreamState '{self.track.id}'>"


def verify_password(password, salt, digest):
    calc = hashlib.md5((password + salt).encode('utf-8')).hexdigest()
    return secrets.compare_digest(calc, digest)


class SecureStreamManagerI(Spotifice.SecureStreamManager):
    """Una sesión autenticada, con un flujo propio."""
    def __init__(self, provider, media_render, user_info, adapter, identity):
        self.provider = provider
        self.media_render = media_render
        self.user_info = user_info
        self.adapter = adapter
        self.identity = identity
        self.stream = None
        self.closed = False
        self.lock = threading.RLock()

    def ensure_open(self):
        if self.closed:
            raise Ice.ObjectNotExistException()

    def get_user_info(self, current=None):
        with self.lock:
            self.ensure_open()
            return self.user_info

    def open_stream(self, track_id, current=None):
        with self.lock:
            self.ensure_open()
            track = self.provider.get_track(track_id)
            self.close_stream()
            self.stream = StreamedFile(track.info, track.path)

    def close_stream(self, current=None):
        with self.lock:
            if self.stream is not None:
                stream, self.stream = self.stream, None
                stream.close()

    def get_chunk(self, chunk_size, current=None):
        with self.lock:
            self.ensure_open()
            if self.stream is None:
                raise Spotifice.StreamError(
                    id2str(self.identity), "No open stream for session")
            stream = self.stream
            try:
                data = stream.read(chunk_size)
                if not data:
                    self.close_stream()
                return data
            except Exception as e:
                self.close_stream()
                raise Spotifice.IOError(
                    stream.track.id, f"Error reading file: {e}")

    def close(self, current=None):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            self.close_stream()
            try:
                self.adapter.remove(self.identity)
            except (Ice.NotRegisteredException,
                    Ice.ObjectAdapterDeactivatedException):
                pass
            finally:
                self.provider.remove_session(self.identity)


class MediaProviderI(Spotifice.MediaProvider):
    def __init__(self, media_dir, users_file='users.json'):
        self.media_dir = Path(media_dir)
        self.tracks = {}  # track_id -> LocalTrack
        self.sessions = {}  # identidad -> SecureStreamManagerI
        self.sessions_lock = threading.RLock()
        with Path(users_file).open(encoding='utf-8') as file:
            self.users = json.load(file)
        self.load_media()

    def get_track(self, track_id):
        try:
            return self.tracks[track_id]
        except KeyError:
            raise Spotifice.TrackError(track_id, "Track not found")

    def load_media(self):
        for filepath in sorted(Path(self.media_dir).iterdir()):
            if not filepath.is_file() or filepath.suffix.lower() != ".mp3":
                continue

            try:
                info = self.track_info(filepath)
            except metadata.UnreadableFile as e:
                logger.warning(f"Skipping '{filepath.name}': {e}")
                continue

            self.tracks[info.id] = LocalTrack(info, filepath)

        logger.info(f"Load media:  {len(self.tracks)} tracks")

    @staticmethod
    def track_info(filepath):
        return Spotifice.TrackInfo(
            id=metadata.identify(filepath),
            title=metadata.title(filepath))

    # ---- MusicLibrary ----
    def get_all_tracks(self, current=None):
        return [each.info for each in self.tracks.values()]

    def get_track_info(self, track_id, current=None):
        return self.get_track(track_id).info

    # ---- AuthManager ----
    def authenticate(self, media_render, username, password, current=None):
        user = self.users.get(username)
        if not user or not verify_password(password, user['salt'], user['digest']):
            raise Spotifice.AuthError(username, "Invalid credentials")

        if media_render is None:
            raise Spotifice.BadReference(reason="Invalid MediaRender reference")
        try:
            valid_render = media_render.ice_timeout(500).ice_isA(
                '::Spotifice::MediaRender')
        except Ice.Exception as e:
            raise Spotifice.BadReference(reason=f"MediaRender not reachable: {e}")
        if not valid_render:
            raise Spotifice.BadReference(reason="Invalid MediaRender reference")

        info = Spotifice.UserInfo(
            username=username,
            fullname=user['fullname'],
            email=user['email'],
            created_at=int(datetime.fromisoformat(
                user['created_at'].replace('Z', '+00:00')).timestamp()))
        identity = Ice.Identity(name=str(uuid.uuid4()))
        session = SecureStreamManagerI(
            self, media_render, info, current.adapter, identity)
        proxy = current.adapter.add(session, identity)
        with self.sessions_lock:
            self.sessions[id2str(identity)] = session
        return Spotifice.SecureStreamManagerPrx.uncheckedCast(proxy)

    def remove_session(self, identity):
        with self.sessions_lock:
            self.sessions.pop(id2str(identity), None)

    def close_sessions(self):
        with self.sessions_lock:
            sessions = list(self.sessions.values())
        for session in sessions:
            session.close()


def shutdown_on_interrupt(ic):
    def shutdown(*_):
        ic.shutdown()

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGINT,  shutdown)
        signal.signal(signal.SIGTERM, shutdown)


def main(ic):
    shutdown_on_interrupt(ic)

    properties = ic.getProperties()
    identity = properties.getPropertyWithDefault(
        'Spotifice.MediaProvider.Identity',  str(uuid.uuid1()))
    media_dir = properties.getPropertyWithDefault(
        'Spotifice.MediaProvider.Content', 'media')
    users_file = properties.getPropertyWithDefault(
        'Spotifice.MediaProvider.UsersFile', 'users.json')
    servant = MediaProviderI(Path(media_dir), Path(users_file))

    adapter = ic.createObjectAdapter("Spotifice.MediaProviderAdapter")
    proxy = adapter.add(servant, ic.stringToIdentity(identity))
    logger.info(f"MediaProvider: {proxy}")

    adapter.activate()

    try:
        while not ic.isShutdown():
            sleep(0.5)
    finally:
        servant.close_sessions()

    logger.info("Server shutdown")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: media_provider.py --Ice.Config=<config-file>")

    with Ice.initialize(sys.argv) as communicator:
        main(communicator)
