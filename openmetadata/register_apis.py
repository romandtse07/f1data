"""Register the source APIs the extracts read as OpenMetadata API services, so lineage starts at them.

One API service per source (f1data.openmetadata.api_service_name), one collection in it, one endpoint
per thing an extract pulls (f1data.openmetadata.api_endpoints). The DAGs' declarations name these
endpoints as their extracts' inputs; the Airflow ingestion draws edges only to entities that exist,
so run this first. Creating again updates in place.

    .venv\\Scripts\\python openmetadata\\register_apis.py [--dry-run]

Reads OM_HOST_PORT and OM_BOT_JWT from the environment (README.md).
"""

import argparse
import os
import sys

from om_api import DEFAULT_HOST, OpenMetadataApi

from f1data.openmetadata import API_COLLECTION, ApiEndpoint, api_endpoints, api_service_name, build_fqn


def requests(endpoints: dict[str, tuple[ApiEndpoint, ...]]) -> list[tuple[str, dict]]:
    """(path, body) for every PUT, services before their collections before their endpoints."""
    calls = []
    for source, found in endpoints.items():
        service = api_service_name(source)
        collection = build_fqn(service, API_COLLECTION)
        calls.append(("/v1/services/apiServices", {
            "name": service, "serviceType": "Rest",
            "description": f"The {source} API, as the f1data extracts call it (registered by openmetadata/register_apis.py).",
        }))
        calls.append(("/v1/apiCollections", {"name": API_COLLECTION, "service": service}))
        calls += [
            ("/v1/apiEndpoints", {"name": e.name, "apiCollection": collection, "endpointURL": e.url, "requestMethod": "GET"})
            for e in found
        ]
    return calls


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="print what would be sent, send nothing")
    args = parser.parse_args(argv)
    calls = requests(api_endpoints())
    if args.dry_run:
        for path, body in calls:
            print(path, body["name"], body.get("endpointURL", ""))
        return 0
    token = os.environ.get("OM_BOT_JWT")
    if not token:
        parser.error("set OM_BOT_JWT")
    api = OpenMetadataApi(os.environ.get("OM_HOST_PORT", DEFAULT_HOST), token)
    for path, body in calls:
        api.put(path, body)
    print(f"{len(calls)} API services, collections and endpoints registered")
    return 0


if __name__ == "__main__":
    sys.exit(main())
