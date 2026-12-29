"""
OpenLineage transport (airflow/Dockerfile): appends events to a file, but only on a stack that
isn't unattended. Where F1DATA_UNATTENDED is set (the cloud VM) it drops them, so no file grows
there with nobody reading it. Takes the file transport's config (log_file_path, append).
"""

import os

from openlineage.client.transport.file import FileConfig, FileTransport

UNATTENDED = "F1DATA_UNATTENDED"


class AttendedFileTransport(FileTransport):
    kind = "f1data_attended_file"
    config_class = FileConfig

    def __init__(self, config: FileConfig) -> None:
        super().__init__(config)
        self.dropping = bool(os.environ.get(UNATTENDED))

    def emit(self, event) -> None:
        if not self.dropping:
            super().emit(event)
