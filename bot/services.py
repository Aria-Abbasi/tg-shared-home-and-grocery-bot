"""Dependency container shared by every router."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime

from aiogram import Bot
from aiogram.types import Message

from bot.pending import ConfirmationStore, ProposalStore
from config import Settings
from db.database import Database
from db.models import Household
from db.pantry_store import (
    ActionLogStore,
    BarcodeCache,
    GroupMessageStore,
    HouseholdStore,
    PantryStore,
    ShoppingStore,
)
from nlp.pantry_parser import PantryParser, ParsedAction
from services.actions import ActionResult, apply_parsed_actions
from services.llm import AsyncLLMClient
from time_utils import utc_now
from vision.barcodes import BarcodeDecoder, BarcodeService

PhotoLoader = Callable[[Bot, Message], Awaitable[bytes]]


async def default_photo_loader(bot: Bot, message: Message) -> bytes:
    if not message.photo:
        raise ValueError("message does not contain a photo")
    buffer = await bot.download(message.photo[-1])
    if buffer is None:
        raise ValueError("photo download returned no data")
    return buffer.getvalue()


@dataclass(slots=True)
class Services:
    settings: Settings
    database: Database
    households: HouseholdStore
    shopping: ShoppingStore
    pantry: PantryStore
    barcodes: BarcodeCache
    group_messages: GroupMessageStore
    action_log: ActionLogStore
    parser: PantryParser
    scanner: BarcodeService
    proposals: ProposalStore
    confirmations: ConfirmationStore
    clock: Callable[[], datetime] = utc_now
    photo_loader: PhotoLoader = default_photo_loader
    llm: AsyncLLMClient | None = None

    def now(self) -> datetime:
        return self.clock()

    @property
    def today(self) -> date:
        return self.local_today()

    def local_today(self, moment: datetime | None = None) -> date:
        current = moment or self.now()
        return current.astimezone(self.settings.tzinfo).date()

    def local_day(self, moment: datetime | None = None) -> str:
        return self.local_today(moment).isoformat()

    async def default_household(self) -> Household:
        return await self.households.get_or_create_default(
            self.settings.default_household_title,
            self.now(),
        )

    async def household_for(self, user_id: int) -> Household:
        household = await self.default_household()
        existing = await self.households.members(household.id)
        role = "owner" if not existing else "member"
        await self.households.add_member(household.id, user_id, role=role, now=self.now())
        return household

    async def remember_checklist(self, household_id: str, chat_id: int, message_id: int) -> None:
        await self.group_messages.set_message(
            household_id,
            chat_id,
            message_id,
            "checklist",
            self.now(),
        )

    async def resolve_chat_id(self, household_id: str) -> int | None:
        chat_id = await self.group_messages.latest_chat_id(household_id)
        if chat_id is not None:
            return chat_id
        member_ids = await self.households.member_ids(household_id)
        return member_ids[0] if member_ids else None

    async def apply_actions(
        self,
        household_id: str,
        user_id: int,
        actions: list[ParsedAction],
    ) -> ActionResult:
        return await apply_parsed_actions(self, household_id, user_id, actions, self.now())

    async def close(self) -> None:
        if self.llm is not None:
            await self.llm.close()


def build_services(
    settings: Settings,
    database: Database,
    *,
    llm: AsyncLLMClient | None = None,
    decoder: BarcodeDecoder | None = None,
    clock: Callable[[], datetime] | None = None,
    photo_loader: PhotoLoader | None = None,
) -> Services:
    """Construct the full dependency graph used by the dispatcher and tests."""

    households = HouseholdStore(database)
    shopping = ShoppingStore(database)
    pantry = PantryStore(database)
    barcodes = BarcodeCache(database)
    group_messages = GroupMessageStore(database)
    action_log = ActionLogStore(database)
    effective_clock = clock or utc_now
    return Services(
        settings=settings,
        database=database,
        households=households,
        shopping=shopping,
        pantry=pantry,
        barcodes=barcodes,
        group_messages=group_messages,
        action_log=action_log,
        parser=PantryParser(llm),
        scanner=BarcodeService(barcodes, decoder),
        proposals=ProposalStore(effective_clock),
        confirmations=ConfirmationStore(effective_clock),
        clock=effective_clock,
        photo_loader=photo_loader or default_photo_loader,
        llm=llm,
    )
