"""Utilidades comunes para acceder al topic de búsqueda de IceStorm."""
import IceStorm


def get_finder_topic(ic):
    properties = ic.getProperties()
    proxy = ic.propertyToProxy('IceStorm.TopicManager.Proxy')
    if proxy is None:
        return None
    manager = IceStorm.TopicManagerPrx.checkedCast(proxy)
    if manager is None:
        raise RuntimeError('Invalid IceStorm TopicManager proxy')
    name = properties.getPropertyWithDefault('Spotifice.Finder.TopicName', 'FinderTopic')
    try:
        return manager.retrieve(name)
    except IceStorm.NoSuchTopic:
        try:
            return manager.create(name)
        except IceStorm.TopicExists:
            # Otro proceso pudo crear el topic entre retrieve y create.
            return manager.retrieve(name)
