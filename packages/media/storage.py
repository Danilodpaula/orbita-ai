from __future__ import annotations

import asyncio
from typing import Any, cast

import boto3


class ObjectStorage:
    def __init__(
        self,
        *,
        endpoint_url: str,
        access_key: str,
        secret_key: str,
        bucket: str,
        region: str,
        auto_create_bucket: bool,
    ) -> None:
        self._bucket = bucket
        self._auto_create_bucket = auto_create_bucket
        self._bucket_ready = False
        self._client: Any = cast(Any, boto3.client)(  # pyright: ignore[reportUnknownMemberType]
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region,
        )

    def _ensure_bucket(self) -> None:
        if self._bucket_ready:
            return
        try:
            self._client.head_bucket(Bucket=self._bucket)
        except Exception:
            if not self._auto_create_bucket:
                raise
            self._client.create_bucket(Bucket=self._bucket)
        self._bucket_ready = True

    def _upload(self, key: str, content: bytes, mime_type: str) -> None:
        self._ensure_bucket()
        self._client.put_object(
            Bucket=self._bucket,
            Key=key,
            Body=content,
            ContentType=mime_type,
        )

    def _download(self, key: str) -> bytes:
        self._ensure_bucket()
        response = self._client.get_object(Bucket=self._bucket, Key=key)
        return cast(bytes, response["Body"].read())

    def _delete(self, key: str) -> None:
        self._ensure_bucket()
        self._client.delete_object(Bucket=self._bucket, Key=key)

    async def upload(self, key: str, content: bytes, mime_type: str) -> None:
        await asyncio.to_thread(self._upload, key, content, mime_type)

    async def download(self, key: str) -> bytes:
        return await asyncio.to_thread(self._download, key)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._delete, key)

    async def ensure_ready(self) -> None:
        await asyncio.to_thread(self._ensure_bucket)
