from enum import Enum, unique


@unique
class DownloadClientEnum(Enum):
    CLOUDDRIVE = "Downloader.clouddrive"


@unique
class PusherEnum(Enum):
    WECHAT = "Notification.wechat"
    TELEGRAM = "Notification.telegram"


@unique
class SystemConfigEnum(Enum):
    SYSTEM_CONFIG = "SystemConfig"
    SUBSCRIBE_PREFERENCE_CONFIG = "SubscribePreferenceConfig"
    AVDB_SIDECAR_CONFIG = "AvdbSidecarConfig"


@unique
class SubscribeStatus(Enum):
    ACTIVE = "active"
    PAUSED = "paused"
    CANCELED = "canceled"
    COMPLETED = "completed"


@unique
class StorageEnum(Enum):
    P115 = "Storage.p115"
