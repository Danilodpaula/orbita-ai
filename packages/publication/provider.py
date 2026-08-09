from __future__ import annotations

from typing import Protocol

from packages.domain.enums import Platform
from packages.publication.schemas import ProviderPublicationResult, PublicationJob


class PublicationProviderError(RuntimeError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message[:500])
        self.code = code[:120]
        self.retryable = retryable
        self.status_code = status_code


class PublicationDeferredError(RuntimeError):
    def __init__(self, reason_code: str, message: str, *, action_required: bool = True) -> None:
        super().__init__(message[:500])
        self.reason_code = reason_code[:120]
        self.action_required = action_required


class PublicationProcessingError(RuntimeError):
    def __init__(self, provider_status: str, *, delay_seconds: float = 30.0) -> None:
        super().__init__(f"external publication is still processing: {provider_status}")
        self.provider_status = provider_status[:120]
        self.delay_seconds = max(1.0, delay_seconds)


class PublicationNotDueError(RuntimeError):
    def __init__(self, delay_seconds: float) -> None:
        super().__init__("scheduled publication is not due yet")
        self.delay_seconds = max(1.0, delay_seconds)


class PublicationInProgressError(RuntimeError):
    pass


class PublicationProvider(Protocol):
    @property
    def platform(self) -> Platform: ...

    async def publish(
        self,
        job: PublicationJob,
        video: bytes,
    ) -> ProviderPublicationResult: ...
