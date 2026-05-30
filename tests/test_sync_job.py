import unittest
from unittest.mock import patch, MagicMock
from openhuman_sync_connectors.sync_job import sync_data

class TestSyncJob(unittest.TestCase):
    @patch('openhuman_sync_connectors.sync_job.auth')
    @patch('openhuman_sync_connectors.sync_job.fetch_incremental_data')
    @patch('openhuman_sync_connectors.sync_job.resolve_conflicts')
    def test_sync_data_with_authentication(self, mock_resolve, mock_fetch, mock_auth):
        """Test that sync_data authenticates and handles incremental sync."""
        mock_auth.get_credentials.return_value = {'token': 'test'}
        mock_fetch.return_value = [{'id': 1, 'timestamp': 100}]
        mock_resolve.return_value = [{'id': 1, 'timestamp': 100}]
        sync_data()
        mock_auth.get_credentials.assert_called_once()
        mock_fetch.assert_called_once()
        mock_resolve.assert_called_once()

if __name__ == '__main__':
    unittest.main()