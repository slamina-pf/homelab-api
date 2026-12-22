"""The one client for the S3-compatible object store (SEC-07, CODE-05).

Only ``files.service`` uses it; other modules store files through that service, never
here (CODE-04). Garage needs path-style addressing; any S3-compatible store works.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from functools import lru_cache
from typing import Any

from aiobotocore.config import AioConfig
from aiobotocore.session import get_session
from botocore.exceptions import BotoCoreError, ClientError

from homelab_api.core.config import get_settings

logger = logging.getLogger(__name__)

CHUNK_BYTES = 64 * 1024


class ObjectStoreError(Exception):
    """The object store is unreachable, timed out or refused the request."""


class ObjectStore:
    """Puts, streams and deletes objects in one bucket, with timeouts on every call."""

    def __init__(self) -> None:
        """Read the connection settings; the client is created on first use."""
        self._settings = get_settings()
        self._stack: AsyncExitStack | None = None
        self._client: Any = None

    async def _get_client(self) -> Any:
        if self._client is None:
            s = self._settings
            config = AioConfig(
                connect_timeout=s.s3_connect_timeout_seconds,
                read_timeout=s.s3_read_timeout_seconds,
                retries={"max_attempts": 2, "mode": "standard"},
                s3={"addressing_style": "path"},
                signature_version="s3v4",
            )
            self._stack = AsyncExitStack()
            self._client = await self._stack.enter_async_context(
                get_session().create_client(
                    "s3",
                    endpoint_url=s.s3_endpoint_url,
                    region_name=s.s3_region,
                    aws_access_key_id=s.s3_access_key_id,
                    aws_secret_access_key=s.s3_secret_access_key,
                    config=config,
                )
            )
        return self._client

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        """Store an object, replacing any object with the same key.

        Args:
            key: Object key.
            data: The content.
            content_type: Its media type.

        Raises:
            ObjectStoreError: The store failed.
        """
        try:
            client = await self._get_client()
            await client.put_object(
                Bucket=self._settings.s3_bucket, Key=key, Body=data, ContentType=content_type
            )
        except (BotoCoreError, ClientError, OSError) as exc:
            raise ObjectStoreError(f"put {key} failed") from exc

    async def open(self, key: str) -> AsyncIterator[bytes]:
        """Start reading an object, then yield it in chunks.

        The first chunk is fetched before this returns, so a missing object or an
        unreachable store raises here, before any response has been sent.

        Args:
            key: Object key.

        Returns:
            An iterator over the object's bytes.

        Raises:
            ObjectStoreError: The store failed or the object is missing.
        """
        try:
            client = await self._get_client()
            response = await client.get_object(Bucket=self._settings.s3_bucket, Key=key)
            body = response["Body"]
            first = await body.read(CHUNK_BYTES)
        except (BotoCoreError, ClientError, OSError) as exc:
            raise ObjectStoreError(f"get {key} failed") from exc

        async def chunks() -> AsyncIterator[bytes]:
            try:
                chunk = first
                while chunk:
                    yield chunk
                    chunk = await body.read(CHUNK_BYTES)
            finally:
                body.close()

        return chunks()

    async def delete(self, key: str) -> None:
        """Delete an object; deleting a missing one succeeds.

        Args:
            key: Object key.

        Raises:
            ObjectStoreError: The store failed.
        """
        try:
            client = await self._get_client()
            await client.delete_object(Bucket=self._settings.s3_bucket, Key=key)
        except (BotoCoreError, ClientError, OSError) as exc:
            raise ObjectStoreError(f"delete {key} failed") from exc

    async def exists(self, key: str) -> bool:
        """Check whether an object exists.

        Args:
            key: Object key.

        Returns:
            True if it exists.

        Raises:
            ObjectStoreError: The store failed for another reason than a missing object.
        """
        try:
            client = await self._get_client()
            await client.head_object(Bucket=self._settings.s3_bucket, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise ObjectStoreError(f"head {key} failed") from exc
        except (BotoCoreError, OSError) as exc:
            raise ObjectStoreError(f"head {key} failed") from exc
        return True

    async def ping(self) -> bool:
        """Check that the bucket is reachable with our credentials.

        Returns:
            True if it is; failures are logged, never raised.
        """
        try:
            client = await self._get_client()
            await client.head_bucket(Bucket=self._settings.s3_bucket)
        except (BotoCoreError, ClientError, OSError):
            logger.exception("Object store health check failed")
            return False
        return True

    async def close(self) -> None:
        """Close the client's connections (on app shutdown)."""
        if self._stack is not None:
            await self._stack.aclose()
            self._stack = None
            self._client = None


@lru_cache
def get_object_store() -> ObjectStore:
    """FastAPI dependency returning the process-wide object store client."""
    return ObjectStore()


async def close() -> None:
    """Close the shared client, if it was created."""
    if get_object_store.cache_info().currsize:
        await get_object_store().close()
