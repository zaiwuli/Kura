from enum import Enum, unique


@unique
class DownloadClientEnum(Enum):
    QBITTORRENT = "Downloader.qbittorrent"
    TRANSMISSION = "Downloader.transmission"
    THUNDER = "Downloader.thunder"
    CLOUDDRIVE = "Downloader.clouddrive"


@unique
class PusherEnum(Enum):
    WECHAT = "Notification.wechat"
    TELEGRAM = "Notification.telegram"
    DISCORD = "Notification.discord"
    BARK = "Notification.bark"


@unique
class SystemConfigEnum(Enum):
    SYSTEM_CONFIG = "SystemConfig"
    SUBSCRIBE_PREFERENCE_CONFIG = "SubscribePreferenceConfig"


@unique
class SubscribeStatus(Enum):
    ACTIVE = "active"
    PAUSED = "paused"
    CANCELED = "canceled"
    COMPLETED = "completed"


@unique
class MediaServerEnum(Enum):
    EMBY = "MediaServer.emby"
    JELLYFIN = "MediaServer.jellyfin"
    PLEX = "MediaServer.plex"
    ZSPACE = "MediaServer.zspace"


@unique
class StorageEnum(Enum):
    P115 = "Storage.p115"
