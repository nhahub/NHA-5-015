"""Upload newly written batch reports using the signed-in Azure CLI account."""
import os
from pathlib import Path
from shutil import which

from azure.core.exceptions import AzureError
from azure.identity import AzureCliCredential
from azure.storage.blob import ContainerClient

from .fitch_succeeded_capture_results import OUTPUT_DIRECTORY


REMOTE_FOLDERS = {
    'settlements': 'settlements',
    'payouts': 'payouts',
    'payout_allocations': 'payout_allocations',
    'bank_statement': 'bank_statements',
}


class ReportUploads:
    def __init__(self, container, root=OUTPUT_DIRECTORY):
        self.container = container
        self.root = root
        self.pending = root / '.pending-uploads'
        self.uploaded = 0
        self.errors = {}

    def report_written(self, path):
        folder = path.parent.name
        if folder not in REMOTE_FOLDERS or path.parent != self.root / folder or path.suffix.lower() != '.csv':
            raise ValueError(f'Unexpected batch report path: {path}')
        marker = self.pending / folder / path.name
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
        self._upload(marker)

    def retry_pending(self, folders=REMOTE_FOLDERS):
        for folder in folders:
            for marker in sorted((self.pending / folder).glob('*')):
                self._upload(marker)

    def _upload(self, marker):
        folder = marker.parent.name
        path = self.root / folder / marker.name
        blob = f'{REMOTE_FOLDERS[folder]}/{path.name}'
        try:
            with path.open('rb') as source:
                self.container.upload_blob(name=blob, data=source, overwrite=True)
            marker.unlink(missing_ok=True)
        except (AzureError, OSError) as exc:
            self.errors[blob] = (str(exc) or type(exc).__name__).splitlines()[0]
        else:
            self.errors.pop(blob, None)
            self.uploaded += 1


def report_container():
    # An IDE opened before Azure CLI was installed can pass on an outdated PATH.
    if os.name == 'nt' and not (which('az.cmd') or which('az')):
        for variable in ('ProgramW6432', 'ProgramFiles', 'ProgramFiles(x86)'):
            base = os.environ.get(variable)
            if base:
                directory = Path(base) / 'Microsoft SDKs' / 'Azure' / 'CLI2' / 'wbin'
                if (directory / 'az.cmd').is_file():
                    os.environ['PATH'] = os.pathsep.join((str(directory), os.environ.get('PATH', '')))
                    break
    return ContainerClient('https://bronzedl.blob.core.windows.net', 'batchfilesdl',
                           credential=AzureCliCredential())
