"""In-memory, clock-injected stores for action previews and confirmations."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from nlp.pantry_parser import ParsedAction

PROPOSAL_TTL = timedelta(hours=1)
CONFIRMATION_TTL = timedelta(minutes=15)
MAX_PROPOSALS = 500


@dataclass(frozen=True, slots=True)
class Proposal:
    token: str
    household_id: str
    user_id: int
    actions: tuple[ParsedAction, ...]
    source: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class Confirmation:
    household_id: str
    user_id: int
    action: str
    created_at: datetime


class ProposalStore:
    """Short-lived parser previews addressed by an opaque token in buttons."""

    def __init__(self, clock: Callable[[], datetime]) -> None:
        self._clock = clock
        self._items: dict[str, Proposal] = {}

    def _prune(self) -> None:
        now = self._clock()
        expired = [
            token
            for token, proposal in self._items.items()
            if now - proposal.created_at > PROPOSAL_TTL
        ]
        for token in expired:
            self._items.pop(token, None)
        if len(self._items) > MAX_PROPOSALS:
            ordered = sorted(self._items.values(), key=lambda proposal: proposal.created_at)
            for proposal in ordered[: len(self._items) - MAX_PROPOSALS]:
                self._items.pop(proposal.token, None)

    def put(
        self,
        household_id: str,
        user_id: int,
        actions: list[ParsedAction],
        source: str,
    ) -> Proposal:
        self._prune()
        token = secrets.token_urlsafe(9)
        while token in self._items:
            token = secrets.token_urlsafe(9)
        proposal = Proposal(
            token=token,
            household_id=household_id,
            user_id=user_id,
            actions=tuple(actions),
            source=source,
            created_at=self._clock(),
        )
        self._items[token] = proposal
        return proposal

    def claim(self, token: str) -> Proposal | None:
        """Synchronously remove and return a proposal so only one callback can apply it."""

        self._prune()
        return self._items.pop(token, None)

    def __len__(self) -> int:
        return len(self._items)


class ConfirmationStore:
    """One pending destructive action per user, discarded after use."""

    def __init__(self, clock: Callable[[], datetime]) -> None:
        self._clock = clock
        self._items: dict[int, Confirmation] = {}

    def put(self, household_id: str, user_id: int, action: str) -> Confirmation:
        confirmation = Confirmation(
            household_id=household_id,
            user_id=user_id,
            action=action,
            created_at=self._clock(),
        )
        self._items[user_id] = confirmation
        return confirmation

    def take(self, user_id: int, action: str | None = None) -> Confirmation | None:
        confirmation = self._items.get(user_id)
        if confirmation is None:
            return None
        if action is not None and confirmation.action != action:
            return None
        if self._clock() - confirmation.created_at > CONFIRMATION_TTL:
            self._items.pop(user_id, None)
            return None
        return self._items.pop(user_id)

    def clear(self, user_id: int) -> None:
        self._items.pop(user_id, None)
