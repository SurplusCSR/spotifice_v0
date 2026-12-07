#!/usr/bin/env python3
import sys
import threading
from time import sleep

import Ice
from finder_topic import get_finder_topic

Ice.loadSlice(f'-I{Ice.getSliceDir()} spotifice_v5.ice')
import Spotifice  # noqa: E402


class MediaFinderListenerI(Spotifice.MediaFinderListener):
    def __init__(self):
        self.event = threading.Event()
        self.lock = threading.Lock()
        self.results = []

    def track_found(self, track_info, provider, current=None):
        with self.lock:
            self.results.append((track_info, provider))
            self.event.set()

    def snapshot(self):
        with self.lock:
            return list(self.results)


def find_track(ic, track_id, timeout=5):
    topic = get_finder_topic(ic)
    if topic is None:
        raise RuntimeError('IceStorm.TopicManager.Proxy is not configured')
    adapter = ic.createObjectAdapter('Spotifice.MediaControlAdapter')
    servant = MediaFinderListenerI()
    listener = Spotifice.MediaFinderListenerPrx.uncheckedCast(
        adapter.addWithUUID(servant))
    adapter.activate()
    try:
        finder = Spotifice.MediaFinderPrx.uncheckedCast(topic.getPublisher())
        finder.find_track(track_id, listener)
        if not servant.event.wait(timeout):
            return None
        return servant.snapshot()[0]
    finally:
        adapter.destroy()


def get_proxy(ic, property, cls):
    proxy = ic.propertyToProxy(property)
    if proxy is None:
        raise RuntimeError(f'Missing proxy for {property}')
    for _ in range(5):
        try:
            proxy.ice_ping()
            break
        except Ice.ConnectionRefusedException:
            sleep(0.5)
    result = cls.checkedCast(proxy)
    if result is None:
        raise RuntimeError(f'Invalid proxy for {property}')
    return result


def main(ic):
    properties = ic.getProperties()
    track_id = properties.getProperty('Spotifice.Finder.TrackId')
    if not track_id:
        track_id = input('Track id to search: ').strip()
    if not track_id:
        print('No track id supplied.')
        return
    result = find_track(ic, track_id)
    if result is None:
        print('No response before the search deadline.')
        return
    track, provider = result
    print(f'Found {track.title} on {provider}')
    render = get_proxy(ic, 'Spotifice.MediaRender.Proxy', Spotifice.MediaRenderPrx)
    render.bind_media_provider(provider)
    render.load_track(track.id)
    render.play()


if __name__ == '__main__':
    with Ice.initialize(sys.argv) as communicator:
        main(communicator)
