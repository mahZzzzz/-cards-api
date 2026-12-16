import unicodedata
from enum import Enum
from pydantic import BaseModel, Field, ConfigDict, field_validator, model_validator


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


# Batch D (agent authorization): workflow-legal transitions that the
# `agent` account role must never perform. The internship plan requires
# "A human approves the spec" (spec -> ready) and "the agent that builds a
# card never validates it" (review -> done); the 9 December review names
# the check "an agent token cannot move a card to Done". Human roles are
# unaffected; enforcement happens at the single card-update transaction in
# app/cards/service.py, so every route that changes status (direct PATCH
# and the assistant confirmation alike) passes through this gate.
AGENT_FORBIDDEN_TRANSITIONS = frozenset({
    (CardStatus.SPEC, CardStatus.READY),
    (CardStatus.REVIEW, CardStatus.DONE),
})


# Characters that Unicode classes as a letter or a symbol, yet render as
# nothing: the Hangul fillers are default-ignorable code points and the empty
# Braille cell is a blank glyph. A category-only test accepts them, so a title
# made solely of them looks like text while displaying nothing.
_INVISIBLE_TEXT_CHARS = frozenset("\u3164\uFFA0\u2800")


def _has_meaningful_text(value: str) -> bool:
    """Return True when the string has at least one visible character.

    Letters, numbers, punctuation and symbols count as visible. Whitespace,
    control characters, zero-width formatters (ZWSP/ZWNJ/ZWJ) and combining
    marks on their own do not, and neither do the visually empty characters in
    _INVISIBLE_TEXT_CHARS. The value is only inspected, never modified, so
    Persian text, ZWNJ inside words, real Braille symbols and emoji are stored
    exactly as sent.
    """

    return any(
        unicodedata.category(char)[0] in "LNPS"
        and char not in _INVISIBLE_TEXT_CHARS
        for char in value
    )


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


def _validate_assignment_exclusivity(assignee, assignee_id):
    """Reject a payload that sets both assignment representations.

    ``assignee`` is the legacy free-text label; ``assignee_id`` is the
    identity-linked reference to ``users.id``. A card is assigned either by
    name or by account, never both at once, so an ambiguous request is a
    422 rather than an arbitrary last-write-wins. Null on either side is
    not a conflict (it clears that representation).
    """

    if assignee is not None and assignee_id is not None:
        raise ValueError("Cannot set both 'assignee' and 'assignee_id'")
    return True


class CardCreate(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=1000)
    assignee: str | None = Field(default=None, max_length=100)
    # Batch B: identity-linked assignment. A non-null value references an
    # existing users.id (human or agent); the legacy assignee text field
    # remains supported. The service checks existence and holds the FK.
    assignee_id: int | None = Field(default=None, ge=1)

    @field_validator("title")
    @classmethod
    def validate_title(cls, value):
        return _validate_text(value)

    @field_validator("assignee")
    @classmethod
    def validate_assignee(cls, value):
        return _validate_assignee(value)

    @model_validator(mode="after")
    def validate_assignment_exclusive(self):
        _validate_assignment_exclusivity(self.assignee, self.assignee_id)
        return self


class CardUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=1000)
    status: CardStatus | None = None
    assignee: str | None = Field(default=None, max_length=100)
    assignee_id: int | None = Field(default=None, ge=1)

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

    @model_validator(mode="after")
    def validate_assignment_exclusive(self):
        _validate_assignment_exclusivity(self.assignee, self.assignee_id)
        return self


class CardRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    description: str
    status: CardStatus
    assignee: str | None = None
    assignee_id: int | None = None


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=200)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    username: str
    role: str


class MeResponse(BaseModel):
    """Batch C: the session-derived identity of the calling token.

    Every field comes from the server-side session join (users row), never
    from client input, so query or body parameters cannot change who is
    reported.
    """

    id: int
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
