
from pydantic import BaseModel, Field


class CardDraft(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    goal: str = Field(min_length=1)
    acceptance_criteria: list[str] = Field(min_length=1)
    dependencies: list[str] = Field(default_factory=list)
    prd_section: str = Field(min_length=1)
    possible_duplicate: bool = False


class Breakdown(BaseModel):
    cards: list[CardDraft] = Field(default_factory=list)
    ambiguities: list[str] = Field(default_factory=list)


class DuplicateMatch(BaseModel):
    """One existing card that a draft resembles, as returned by detection."""

    id: int | None = None
    title: str
    similarity: float


class CardDraftPreview(CardDraft):
    """Preview-only draft: adds duplicate hints without touching generation.

    ``CardDraft`` stays the LLM response model, so this field never appears
    in the prompt schema sent to the model.
    """

    duplicate_matches: list[DuplicateMatch] = Field(default_factory=list)


class BreakdownPreview(Breakdown):
    """Response model for ``/prd/preview`` (additive to ``Breakdown``)."""

    cards: list[CardDraftPreview] = Field(default_factory=list)
