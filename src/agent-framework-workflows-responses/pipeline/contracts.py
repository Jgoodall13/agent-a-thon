"""Partner contracts: read only from the allowlisted Blob container.

The model never fetches a URL. Code reads the contract named in the onboarding request
from one container (CONTRACTS_CONTAINER_URL), after validating the name, and hands the
text to the analysts. That's the "allowlisted fetch" from plan §5, enforced in code.
"""

import os
import re

import yaml
from azure.identity.aio import DefaultAzureCredential
from azure.storage.blob.aio import ContainerClient

DEFAULT_CONTAINER_URL = "https://stagentathonkb.blob.core.windows.net/partner-contracts"
MAX_CONTRACT_BYTES = 512 * 1024

_SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_FILE = re.compile(r"^[a-z0-9][a-z0-9.-]*\.(?:ya?ml|json)$")
_HTTP_METHODS = ("get", "post", "put", "patch", "delete")


class ContractNotFoundError(LookupError):
    pass


async def fetch_contract(partner_slug: str, file_name: str) -> str:
    """The contract text from `<container>/<partner_slug>/<file_name>`."""
    if not _SLUG.match(partner_slug) or not _FILE.match(file_name):
        raise ContractNotFoundError(f"Not an allowed contract name: {partner_slug}/{file_name}")
    blob_name = f"{partner_slug}/{file_name}"
    container_url = os.environ.get("CONTRACTS_CONTAINER_URL", DEFAULT_CONTAINER_URL)
    async with DefaultAzureCredential() as credential:
        async with ContainerClient.from_container_url(container_url, credential=credential) as container:
            blob = container.get_blob_client(blob_name)
            if not await blob.exists():
                raise ContractNotFoundError(f"No contract at {blob_name} in the partner-contracts container.")
            props = await blob.get_blob_properties()
            if props.size > MAX_CONTRACT_BYTES:
                raise ContractNotFoundError(f"Contract {blob_name} is larger than {MAX_CONTRACT_BYTES} bytes.")
            data = await (await blob.download_blob()).readall()
    return data.decode("utf-8")


def contract_operations(contract_text: str) -> list[tuple[str, str, str]]:
    """(operationId, METHOD, path) for every operation, parsed deterministically.

    Used to check the LLM's ContractSpec for coverage: every operation must be analysed.
    """
    spec = yaml.safe_load(contract_text) or {}
    operations = []
    for path, item in (spec.get("paths") or {}).items():
        for method in _HTTP_METHODS:
            if isinstance(item, dict) and isinstance(item.get(method), dict):
                op = item[method]
                operations.append((op.get("operationId") or f"{method} {path}", method.upper(), path))
    return operations
