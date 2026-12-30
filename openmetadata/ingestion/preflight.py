"""Start a workflow without running it: exits non-zero when `metadata ingest` couldn't do its work.

refresh.py runs it before deleting the DAG edges. Building the workflow parses the config, connects
to OpenMetadata and tests the source's connection (the Airflow DB); one authenticated call checks
the token, which the server's version check doesn't.
"""

import sys
from pathlib import Path

from metadata.config.common import load_config_file
from metadata.generated.schema.entity.services.pipelineService import PipelineService
from metadata.workflow.metadata import MetadataWorkflow


def main(config_path: str) -> None:
    workflow = MetadataWorkflow.create(load_config_file(Path(config_path)))
    workflow.metadata.list_entities(entity=PipelineService, limit=1)
    print(f"{config_path}: ready")


if __name__ == "__main__":
    main(sys.argv[1])
