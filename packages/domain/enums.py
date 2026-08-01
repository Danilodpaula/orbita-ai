from enum import StrEnum


class TopicStatus(StrEnum):
    DISCOVERED = "discovered"
    SELECTED = "selected"
    RESEARCHING = "researching"
    SCRIPTED = "scripted"
    REJECTED = "rejected"
    ARCHIVED = "archived"


class SourceType(StrEnum):
    PRIMARY = "primary"
    DOCUMENTATION = "documentation"
    NEWS = "news"
    SOCIAL = "social"
    OTHER = "other"


class ScriptStatus(StrEnum):
    DRAFT = "draft"
    VALIDATED = "validated"
    APPROVED = "approved"
    REJECTED = "rejected"


class MediaType(StrEnum):
    VOICEOVER = "voiceover"
    IMAGE = "image"
    SUBTITLE = "subtitle"
    VIDEO = "video"
    THUMBNAIL = "thumbnail"


class MediaStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class Platform(StrEnum):
    YOUTUBE = "youtube"
    TIKTOK = "tiktok"


class PublicationStatus(StrEnum):
    SCHEDULED = "scheduled"
    PUBLISHING = "publishing"
    PUBLISHED = "published"
    FAILED = "failed"
    CANCELLED = "cancelled"
