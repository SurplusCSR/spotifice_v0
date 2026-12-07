#!/usr/bin/env python3

import sys
from time import sleep

import Ice

Ice.loadSlice(f'-I{Ice.getSliceDir()} spotifice_v3.ice')
import Spotifice  # type: ignore # noqa: E402


def get_proxy(ic, property, cls):
    proxy = ic.propertyToProxy(property)

    for _ in range(5):
        try:
            proxy.ice_ping()
            break
        except Ice.ConnectionRefusedException:
            sleep(0.5)

    object = cls.checkedCast(proxy)
    if object is None:
        raise RuntimeError(f'Invalid proxy for {property}')

    return object


def main(ic):
    provider = get_proxy(ic, 'Spotifice.MediaProvider.Proxy', Spotifice.MediaProviderPrx)
    render = get_proxy(ic, 'Spotifice.MediaRender.Proxy', Spotifice.MediaRenderPrx)

    tracks = provider.get_all_tracks()
    for track in tracks:
        print(f"- {track.title}")
    if not tracks:
        print("No tracks found.")
        return

    # Credenciales de ejemplo del enunciado, no de una cuenta real.
    session = provider.authenticate(render, 'user', 'secret')
    try:
        render.bind_media_provider(provider, session)
        render.load_track(tracks[0].id)
        render.play()
        sleep(5)
        render.stop()
    finally:
        try:
            render.unbind_media_provider()
        finally:
            session.close()


if __name__ == '__main__':
    if len(sys.argv) < 2:
        sys.exit("Usage: media_control.py --Ice.Config=<config-file>")

    with Ice.initialize(sys.argv) as communicator:
        main(communicator)
