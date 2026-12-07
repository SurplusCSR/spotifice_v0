"""Descubrimiento de servidores mediante un topic de IceStorm."""
import logging
from time import monotonic, sleep

import Ice
import IceStorm
import Spotifice

logger = logging.getLogger(__name__)


def get_discovery_topic(ic):
    proxy = ic.propertyToProxy('IceStorm.TopicManager.Proxy')
    if proxy is None:
        return None
    manager = IceStorm.TopicManagerPrx.checkedCast(proxy)
    if manager is None:
        raise RuntimeError('Invalid IceStorm TopicManager proxy')
    name = ic.getProperties().getPropertyWithDefault(
        'Spotifice.Discovery.TopicName', 'DiscoveryTopic')
    try:
        return manager.retrieve(name)
    except IceStorm.NoSuchTopic:
        try:
            return manager.create(name)
        except IceStorm.TopicExists:
            return manager.retrieve(name)


def run_announcements(ic, proxy):
    topic = get_discovery_topic(ic)
    if topic is None:
        logger.warning('IceStorm not configured; discovery disabled')
        while not ic.isShutdown():
            sleep(0.1)
        return

    interval = float(ic.getProperties().getPropertyWithDefault(
        'Spotifice.Discovery.AnnounceIntervalSecs', '15'))
    if interval <= 0:
        raise ValueError('Announce interval must be positive')
    publisher = Spotifice.AnnounceListenerPrx.uncheckedCast(
        topic.getPublisher()).ice_timeout(500)
    next_announcement = monotonic()
    try:
        while not ic.isShutdown():
            now = monotonic()
            if now >= next_announcement:
                try:
                    publisher.server_up(proxy)
                except Ice.Exception as exc:
                    logger.warning('Announcement failed: %s', exc)
                next_announcement = monotonic() + interval
            sleep(min(0.1, interval))
    finally:
        try:
            publisher.server_down(proxy)
        except Ice.Exception as exc:
            logger.warning('Shutdown announcement failed: %s', exc)
