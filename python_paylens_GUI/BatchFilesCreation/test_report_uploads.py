import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from azure.core.exceptions import ServiceRequestError

from BatchFilesCreation.report_uploads import ReportUploads, report_container


class ReportUploadTests(unittest.TestCase):
    def test_upload_only_written_reports_and_retry_only_pending(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            client = Mock()
            saved = {}

            def upload(name, data, overwrite):
                self.assertTrue(overwrite)
                saved[name] = data.read()

            client.upload_blob.side_effect = upload
            uploads = ReportUploads(client, root)
            for local, remote in [('settlements', 'settlements'), ('payouts', 'payouts'),
                                  ('bank_statement', 'bank_statements'), ('payout_allocations', 'payout_allocations')]:
                folder = root / local
                folder.mkdir()
                (folder / 'old.csv').write_bytes(b'previously uploaded')
                path = folder / 'new.CSV'
                path.write_bytes(b'a,b\r\n1,2\r\n')
                uploads.report_written(path)
                self.assertEqual(saved[f'{remote}/new.CSV'], path.read_bytes())
            self.assertEqual(uploads.uploaded, 4)
            path.write_bytes(b'updated')
            client.upload_blob.side_effect = ServiceRequestError('offline')
            uploads.report_written(path)
            self.assertEqual(set(uploads.errors), {'payout_allocations/new.CSV'})
            client.upload_blob.side_effect = upload
            retry = ReportUploads(client, root)
            retry.retry_pending()
            retry.retry_pending()
            self.assertEqual(retry.uploaded, 1)
            self.assertEqual(saved['payout_allocations/new.CSV'], b'updated')
            self.assertEqual(len(saved), 4)

    @unittest.skipUnless(os.name == 'nt', 'Windows CLI installation paths')
    def test_finds_cli_when_ide_path_is_stale(self):
        with TemporaryDirectory() as temp:
            directory = Path(temp) / 'Microsoft SDKs' / 'Azure' / 'CLI2' / 'wbin'
            directory.mkdir(parents=True)
            (directory / 'az.cmd').touch()
            with patch.dict(os.environ, {'PATH': '', 'ProgramW6432': temp}), \
                 patch('BatchFilesCreation.report_uploads.ContainerClient'):
                report_container()
                self.assertEqual(os.environ['PATH'].split(os.pathsep)[0], str(directory))
