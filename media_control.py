#!/usr/bin/env python3
import sys
from time import monotonic, sleep

import Ice

Ice.loadSlice(f'-I{Ice.getSliceDir()} spotifice_v6.ice')
import Spotifice  # noqa: E402


def wait_for_servers(directory, timeout=30, interval=0.25):
    deadline = monotonic() + timeout
    while True:
        providers = directory.get_media_providers()
        renders = directory.get_media_renders()
        if providers and renders:
            return providers, renders
        remaining = deadline - monotonic()
        if remaining <= 0:
            return providers, renders
        sleep(min(interval, remaining))


def main(ic):
    proxy = ic.propertyToProxy('Spotifice.MediaDirectory.Proxy')
    if proxy is None:
        raise RuntimeError('Missing MediaDirectory proxy')
    directory = Spotifice.MediaDirectoryPrx.checkedCast(proxy)
    if directory is None:
        raise RuntimeError('Invalid MediaDirectory proxy')
    providers, renders = wait_for_servers(directory)
    if not providers or not renders:
        print('No provider or render available before the deadline.')
        return
    provider, render = providers[0], renders[0]
    tracks = provider.get_all_tracks()
    for track in tracks:
        print(f'- {track.title}')
    if not tracks:
        print('No tracks found.')
        return
    render.bind_media_provider(provider)
    render.load_track(tracks[0].id)
    render.play()


if __name__ == '__main__':
    with Ice.initialize(sys.argv) as communicator:
        main(communicator)
