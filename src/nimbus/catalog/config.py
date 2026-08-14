"""Catalog configuration: host, credentials, size policy.

**The token is read from the environment and never written down here.** Not a
default, not a placeholder, not an example that someone edits and commits. A
personal access token in a repository is a credential leak whether or not the
repository is private today.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

#: Environment variable holding the personal access token.
PAT_ENV_VAR = "NIMBUS_CATALOG_PAT"

#: Payloads at or above this size are left outside the catalog and referenced.
#: **Unset until MinIO exists** — Phase 0 item 4 left it open, and guessing a
#: threshold would mean either uploading something that should be external or
#: externalising something that could simply have been uploaded.
DEFAULT_UPLOAD_MAX_BYTES: int | None = None


@dataclass(frozen=True, slots=True)
class CatalogConfig:
    """Where records go and how large payloads are handled."""

    host: str
    #: Base URI for payloads held outside the catalog. Self-hosted MinIO, per
    #: Phase 0 item 4 — which means *we* are the guarantor that objects do not
    #: move, and the SHA-256 in each external reference is the only integrity
    #: check in the system.
    external_base_uri: str | None = None
    upload_max_bytes: int | None = DEFAULT_UPLOAD_MAX_BYTES

    @property
    def token(self) -> str:
        """The PAT, from the environment. Raises if absent.

        Read on access rather than stored on the instance so a config object
        can be logged, repr'd or pickled without carrying the credential.
        """
        token = os.environ.get(PAT_ENV_VAR)
        if not token:
            raise RuntimeError(
                f"{PAT_ENV_VAR} is not set. The catalog token is read from the "
                "environment and never stored in configuration or source."
            )
        return token

    def is_external(self, size_bytes: int) -> bool:
        """Whether a payload of this size goes outside the catalog.

        With no threshold configured, nothing is externalised: uploading is the
        conservative default, because a payload inside the catalog is one the
        catalog can account for. Externalising by guess would put objects
        somewhere nothing yet guarantees.
        """
        if self.upload_max_bytes is None:
            return False
        return size_bytes >= self.upload_max_bytes
