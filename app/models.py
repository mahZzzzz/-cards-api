import unicodedata
from enum import Enum
from pydantic import BaseModel, Field, ConfigDict, field_validator


class CardStatus(str, Enum):
    SPEC = "spec"
    READY = "ready"
    IN_PROGRESS = "in_progress"
    REVIEW = "review"
    DONE = "done"


# Shared by the card update endpoint and the assistant's move proposals.
ALLOWED_TRANSITIONS = {
    CardStatus.SPEC: {CardStatus.READY},
    CardStatus.READY: {CardStatus.IN_PROGRESS},
    CardStatus.IN_PROGRESS: {CardStatus.REVIEW},
    CardStatus.REVIEW: {CardStatus.DONE},
    CardStatus.DONE: set(),
}


def _has_meaningful_text(value: str) -> bool:
    """Return True when the string has at least one visible character.

    Letters, numbers, punctuation and symbols count as visible. Whitespace,
    control characters, zero-width formatters (ZWSP/ZWNJ/ZWJ) and combining
    marks on their own do not.
    """

    return any(unicodedata.category(char)[0] in "LNPS" for char in value)


def _validate_text(value: str) -> str:
    if not _has_meaningful_text(value):
        raise ValueError("Text cannot be empty or contain only invisible characters")
    return value


def _validate_assignee(value):
    if value is None:
        return value
    if not isinstance(value, str):
        raise ValueError("Assignee must be a string or null")
    if not _has_meaningful_text(value):
        raise ValueError("Assignee cannot be empty or whitespace-only")
    return value


class CardCreate(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=1000)
    assignee: str | None = Field(default=None, max_length=100)

    @field_validator("title")
    @classmethod
    def validate_title(cls, value):
        return _validate_text(value)

    @field_validator("assignee")
    @classmethod
    def validate_assignee(cls, value):
        return _validate_assignee(value)


class CardUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=1000)
    status: CardStatus | None = None
    assignee: str | None = Field(default=None, max_length=100)

    @field_validator("title")
    @classmethod
    def validate_title(cls, value):
        if value is None:
            return value
        return _validate_text(value)

    @field_validator("assignee")
    @classmethod
    def validate_assignee(cls, value):
        return _validate_assignee(value)


class CardRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    description: str
    status: CardStatus
    assignee: str | None = None


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=200)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    username: str
    role: str


class Comment(BaseModel):
    author: str = Field(min_length=1, max_length=100)
    text: str = Field(min_length=1, max_length=5000)


class CommentCreate(BaseModel):
    """Request payload for a comment.

    The author is always derived from the authenticated user, never from
    the request body. Any ``author`` sent by old clients is ignored.
    """

    text: str = Field(min_length=1, max_length=5000)

    @field_validator("text")
    @classmethod
    def validate_text(cls, value):
        return _validate_text(value)


class CommentRead(Comment):
    model_config = ConfigDict(from_attributes=True)

    id: int
    card_id: int


# Backwards/alternative aliases used by callers and tests
CommentIn = CommentCreate
CommentOut = CommentRead
CommentModel = Comment
