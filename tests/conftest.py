"""Shared pytest fixtures: fake Telegram session, database, services, builders."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import pytest_asyncio
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.methods import (
    AnswerCallbackQuery,
    DeleteMessage,
    EditMessageReplyMarkup,
    EditMessageText,
    GetFile,
    GetMe,
    SendChatAction,
    SendMessage,
    SetMyCommands,
)
from aiogram.types import CallbackQuery, Chat, File, Message, Update, User

from bot.factory import create_dispatcher
from bot.services import Services, build_services
from config import Settings
from db.database import Database
from services.llm import AsyncLLMClient

BOT_TOKEN = "123456789:" + "A" * 35
USER_ID = 111
OTHER_USER_ID = 222
CHAT_ID = 111
NOW = datetime(2025, 3, 10, 9, 0, tzinfo=UTC)

USER = User(id=USER_ID, is_bot=False, first_name="Ada", username="ada")
OTHER_USER = User(id=OTHER_USER_ID, is_bot=False, first_name="Grace", username="grace")
CHAT = Chat(id=CHAT_ID, type="private")


class RecordingSession(BaseSession):
    """Telegram Bot API session that records outgoing methods and answers locally."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[Any] = []
        self._message_id = 500
        self.bot_user = User(id=999, is_bot=True, first_name="Pantry Bot", username="pantry_bot")

    async def make_request(self, bot: Bot, method: Any, timeout: int | None = None) -> Any:
        self.requests.append(method)
        if isinstance(method, GetMe):
            return self.bot_user
        if isinstance(method, GetFile):
            return File(
                file_id="file-1",
                file_unique_id="uniq-1",
                file_size=2048,
                file_path="photos/barcode.jpg",
            )
        if isinstance(method, (SendMessage, EditMessageText)):
            self._message_id += 1
            chat_id = getattr(method, "chat_id", None)
            chat = Chat(id=int(chat_id), type="private") if chat_id is not None else CHAT
            return Message(
                message_id=self._message_id,
                date=NOW,
                chat=chat,
                text=getattr(method, "text", None),
                reply_markup=getattr(method, "reply_markup", None),
            )
        if isinstance(
            method,
            (
                AnswerCallbackQuery,
                SendChatAction,
                DeleteMessage,
                EditMessageReplyMarkup,
                SetMyCommands,
            ),
        ):
            return True
        return True

    async def stream_content(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        timeout: int = 30,
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ):
        yield b"image-bytes"

    async def close(self) -> None:
        return None

    def of_type(self, method_type: Any) -> list[Any]:
        return [request for request in self.requests if isinstance(request, method_type)]

    def sent_texts(self) -> list[str]:
        return [request.text for request in self.of_type(SendMessage)]

    def edited_texts(self) -> list[str]:
        return [request.text for request in self.of_type(EditMessageText)]

    def callbacks_answered(self) -> list[AnswerCallbackQuery]:
        return self.of_type(AnswerCallbackQuery)


class MutableClock:
    def __init__(self, start: datetime = NOW) -> None:
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def advance(self, **kwargs: int) -> datetime:
        self.current += timedelta(**kwargs)
        return self.current


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        bot_token=BOT_TOKEN,
        allowed_user_ids=frozenset({USER_ID}),
        database_path=tmp_path / "pantry.db",
        openai_base_url="https://llm.example.test/v1",
        openai_api_key="test-key",
        openai_model="test-model",
        default_household_title="Test Home",
        expiry_alert_hour=8,
        expiry_alert_minute=0,
        expiry_window_days=3,
        timezone="UTC",
        log_level="INFO",
        log_json=False,
        llm_timeout_seconds=2.0,
        llm_max_retries=3,
        environment="test",
    )


@pytest.fixture
def clock() -> MutableClock:
    return MutableClock(NOW)


@pytest_asyncio.fixture
async def database(settings: Settings):
    db = Database(settings.database_path)
    await db.initialize()
    yield db
    await db.close()


@pytest_asyncio.fixture
async def services(settings: Settings, database: Database, clock: MutableClock) -> Services:
    return build_services(settings, database, clock=clock)


@pytest_asyncio.fixture
async def household(services: Services):
    record = await services.default_household()
    await services.households.add_member(record.id, USER_ID, role="owner", now=NOW)
    return record


@pytest.fixture
def make_services(settings: Settings, database: Database, clock: MutableClock):
    def factory(*, llm=None, decoder=None, photo_loader=None) -> Services:
        return build_services(
            settings,
            database,
            llm=llm,
            decoder=decoder,
            clock=clock,
            photo_loader=photo_loader,
        )

    return factory


@pytest.fixture
def dispatcher(services: Services) -> Dispatcher:
    return create_dispatcher(services)


@pytest.fixture
def dispatcher_factory():
    def factory(services: Services) -> Dispatcher:
        return create_dispatcher(services)

    return factory


@pytest.fixture
def bot() -> Bot:
    return Bot(token=BOT_TOKEN, session=RecordingSession())


@pytest.fixture
def session(bot: Bot) -> RecordingSession:
    return bot.session


async def noop_sleep(_seconds: float) -> None:
    return None


@pytest.fixture
def make_llm():
    def factory(handler, *, max_retries: int = 3) -> AsyncLLMClient:
        return AsyncLLMClient(
            base_url="https://llm.example.test/v1",
            api_key="test-key",
            model="test-model",
            timeout_seconds=2.0,
            max_retries=max_retries,
            transport=httpx.MockTransport(handler),
            sleep=noop_sleep,
        )

    return factory


def completion(content: str, status: int = 200) -> httpx.Response:
    return httpx.Response(
        status,
        json={"choices": [{"message": {"role": "assistant", "content": content}}]},
    )


def json_completion(payload: dict[str, Any], status: int = 200) -> httpx.Response:
    return completion(json.dumps(payload), status)


def make_message(
    text: str | None = None,
    *,
    user: User = USER,
    chat: Chat = CHAT,
    message_id: int = 1,
    caption: str | None = None,
    photo: list[Any] | None = None,
) -> Message:
    return Message(
        message_id=message_id,
        date=NOW,
        chat=chat,
        from_user=user,
        text=text,
        caption=caption,
        photo=photo,
    )


def make_callback(
    data: str,
    *,
    user: User = USER,
    message: Message | None = None,
    callback_id: str = "cb-1",
) -> CallbackQuery:
    return CallbackQuery(
        id=callback_id,
        from_user=user,
        chat_instance="chat-instance-1",
        data=data,
        message=message or make_message("menu"),
    )


def message_update(message: Message) -> Update:
    return Update(update_id=1001, message=message)


def callback_update(callback: CallbackQuery) -> Update:
    return Update(update_id=1002, callback_query=callback)
