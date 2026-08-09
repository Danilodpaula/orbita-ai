from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Protocol

from packages.contracts.messages import MessageEnvelope, PublicationPublishRequested
from packages.domain.enums import Platform
from packages.media.storage import ObjectStorage
from packages.publication.provider import (
    PublicationDeferredError,
    PublicationNotDueError,
    PublicationProcessingError,
    PublicationProvider,
    PublicationProviderError,
)
from packages.publication.schemas import (
    ProviderPublicationResult,
    PublicationExecutionResult,
    PublicationJob,
)


class PublicationExecutionRepository(Protocol):
    async def acquire(
        self,
        command: MessageEnvelope[PublicationPublishRequested],
    ) -> PublicationJob | None: ...

    async def release(
        self,
        command: MessageEnvelope[PublicationPublishRequested],
        *,
        error_code: str,
    ) -> None: ...

    async def record_pending(
        self,
        command: MessageEnvelope[PublicationPublishRequested],
        result: ProviderPublicationResult,
    ) -> None: ...

    async def complete(
        self,
        command: MessageEnvelope[PublicationPublishRequested],
        result: ProviderPublicationResult,
    ) -> None: ...

    async def defer(
        self,
        command: MessageEnvelope[PublicationPublishRequested],
        *,
        reason_code: str,
        action_required: bool,
    ) -> None: ...

    async def fail(
        self,
        command: MessageEnvelope[PublicationPublishRequested],
        *,
        error_code: str,
        error_message: str,
        retryable: bool,
    ) -> None: ...


class PublicationExecutionService:
    def __init__(
        self,
        repository: PublicationExecutionRepository,
        storage: ObjectStorage,
        providers: Mapping[Platform, PublicationProvider],
    ) -> None:
        self._repository = repository
        self._storage = storage
        self._providers = dict(providers)

    async def execute(
        self,
        command: MessageEnvelope[PublicationPublishRequested],
        *,
        now: datetime | None = None,
    ) -> PublicationExecutionResult:
        job = await self._repository.acquire(command)
        if job is None:
            return PublicationExecutionResult(publication_id=None, duplicate_message=True)
        current_time = now or datetime.now(UTC)
        if (
            job.platform == Platform.TIKTOK
            and job.existing_external_id is None
            and job.scheduled_at > current_time
        ):
            delay = (job.scheduled_at - current_time).total_seconds()
            await self._repository.release(command, error_code="tiktok_publication_not_due")
            raise PublicationNotDueError(delay)
        if job.quality_score < command.payload.minimum_quality_score:
            error = PublicationProviderError(
                "publication_quality_below_command_minimum",
                "publication quality is below the command minimum",
                retryable=False,
            )
            await self._repository.release(command, error_code=error.code)
            raise error

        provider = self._providers.get(job.platform)
        if provider is None:
            reason = f"{job.platform.value}_credentials_unavailable"
            await self._repository.defer(
                command,
                reason_code=reason,
                action_required=True,
            )
            return PublicationExecutionResult(
                publication_id=job.publication_id,
                deferred=True,
            )

        try:
            video = await self._storage.download(job.storage_key)
            if hashlib.sha256(video).hexdigest() != job.checksum_sha256:
                raise PublicationProviderError(
                    "publication_media_checksum_mismatch",
                    "stored publication video does not match its checksum",
                    retryable=False,
                )
            result = await provider.publish(job, video)
        except PublicationDeferredError as exc:
            await self._repository.defer(
                command,
                reason_code=exc.reason_code,
                action_required=exc.action_required,
            )
            return PublicationExecutionResult(
                publication_id=job.publication_id,
                deferred=True,
            )
        except PublicationProviderError as exc:
            await self._repository.release(command, error_code=exc.code)
            raise
        except Exception:
            await self._repository.release(
                command,
                error_code="publication_unexpected_provider_failure",
            )
            raise

        if not result.completed:
            await self._repository.record_pending(command, result)
            raise PublicationProcessingError(result.provider_status)
        await self._repository.complete(command, result)
        return PublicationExecutionResult(
            publication_id=job.publication_id,
            external_id=result.external_id,
        )

    async def fail(
        self,
        command: MessageEnvelope[PublicationPublishRequested],
        exc: Exception,
    ) -> None:
        if isinstance(exc, PublicationProviderError):
            error_code = exc.code
            error_message = str(exc)
            retryable = exc.retryable
        else:
            error_code = f"unexpected_{type(exc).__name__.casefold()}"[:120]
            error_message = "publication failed after exhausting safe retries"
            retryable = False
        await self._repository.fail(
            command,
            error_code=error_code,
            error_message=error_message,
            retryable=retryable,
        )
