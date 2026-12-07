#!/usr/bin/env python3
import logging
import sys
import threading
from time import sleep

import Ice

Ice.loadSlice(f'-I{Ice.getSliceDir()} spotifice_v6.ice')
import Spotifice  # noqa: E402
from discovery import get_discovery_topic  # noqa: E402

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('MediaDirectory')


class MediaDirectoryI(Spotifice.MediaDirectory):
    def __init__(self):
        self.providers = {}
        self.renders = {}
        self.lock = threading.Lock()

    def server_up(self, proxy, current=None):
        if proxy is None:
            logger.warning('Ignoring null announcement')
            return
        try:
            candidate = proxy.ice_timeout(500)
            if candidate.ice_isA(Spotifice.MediaProvider.ice_staticId()):
                target = self.providers
                typed = Spotifice.MediaProviderPrx.uncheckedCast(proxy)
            elif candidate.ice_isA(Spotifice.MediaRender.ice_staticId()):
                target = self.renders
                typed = Spotifice.MediaRenderPrx.uncheckedCast(proxy)
            else:
                logger.warning('Ignoring announcement of unknown type: %s', proxy)
                return
            identity = Ice.identityToString(proxy.ice_getIdentity())
            with self.lock:
                target[identity] = typed
        except Ice.Exception as exc:
            logger.warning('Ignoring unreachable announcement: %s', exc)

    def server_down(self, proxy, current=None):
        if proxy is None:
            return
        identity = Ice.identityToString(proxy.ice_getIdentity())
        # Do not contact the server: it may already be stopped.
        with self.lock:
            self.providers.pop(identity, None)
            self.renders.pop(identity, None)

    def get_media_providers(self, current=None):
        with self.lock:
            return list(self.providers.values())

    def get_media_renders(self, current=None):
        with self.lock:
            return list(self.renders.values())


def main(ic):
    properties = ic.getProperties()
    identity = properties.getPropertyWithDefault(
        'Spotifice.MediaDirectory.Identity', 'directory')
    topic = get_discovery_topic(ic)
    if topic is None:
        raise RuntimeError('IceStorm.TopicManager.Proxy is required for MediaDirectory')
    adapter = ic.createObjectAdapter('Spotifice.MediaDirectoryAdapter')
    proxy = adapter.add(MediaDirectoryI(), ic.stringToIdentity(identity))
    adapter.activate()
    topic.subscribeAndGetPublisher({}, proxy)
    logger.info('MediaDirectory: %s', proxy)
    try:
        while not ic.isShutdown():
            sleep(0.1)
    finally:
        try:
            topic.unsubscribe(proxy)
        except Ice.Exception as exc:
            logger.warning('Could not unsubscribe directory: %s', exc)


if __name__ == '__main__':
    import signal
    with Ice.initialize(sys.argv) as communicator:
        def shutdown(*_):
            communicator.shutdown()
        signal.signal(signal.SIGINT, shutdown)
        signal.signal(signal.SIGTERM, shutdown)
        main(communicator)
