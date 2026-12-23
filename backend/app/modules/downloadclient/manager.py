from typing import List

from app.enums import DownloadClientEnum
from app.modules.downloadclient.base import BaseDownloader
from app.modules.downloadclient.cloudnas.cloudnas import CloudNas
from app.utils.log import logger


class DownloadManager:
    def __init__(self):
        self.downloaders: List[BaseDownloader] = []

    def register(self, downloader: BaseDownloader):
        self.downloaders.append(downloader)

    def download(self, downloader_name, magnet, save_path) -> tuple[bool, str | None]:
        is_edk = isinstance(magnet, str) and magnet.startswith('ed2k://')
        if is_edk and downloader_name != DownloadClientEnum.CLOUDDRIVE.value:
            logger.warning(f'action=download | client={downloader_name} | magnet={magnet} | reason=edk_not_supported')
            return False, 'ed2k 链接不支持该下载器'
        for downloader in self.downloaders:
            if downloader_name == downloader.name:
                return downloader.download(magnet, save_path)
        logger.error(f'action=download | client={downloader_name} | magnet={magnet} | save_path={save_path} | reason=downloader_not_found')
        return False, f'下载器 {downloader_name} 未找到'

    def reload(self, name, config: dict):
        self.downloaders = [downloader for downloader in self.downloaders if downloader.name != name]
        if name == DownloadClientEnum.CLOUDDRIVE.value:
            self.register(CloudNas(config))


downloadManager = DownloadManager()
