from django.conf import settings
from django.core.files.storage import FileSystemStorage


class PrivateFileStorage(FileSystemStorage):
    def __init__(self):
        super().__init__(location=settings.PRIVATE_STORAGE_ROOT)

    def url(self, name):
        raise NotImplementedError("Private files require an authorized download view.")
