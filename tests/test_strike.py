"""Test suite for the strike commands."""

__all__: Sequence[str] = (
    "TestMissingManualModerationWarningChannel",
    "TestReportedMessageDestination",
)

import asyncio
import logging
from typing import override
lazy from collections.abc import AsyncIterator, Sequence
lazy from pathlib import Path
lazy from types import SimpleNamespace
lazy from typing import Final, cast

import pytest
lazy import discord

import config
from config._accessor import SettingsAccessor
lazy from cogs.startup import StartupCog
lazy from cogs.strike import ManualModerationCog, StrikeContextCommandsCog
lazy from utils import TeXBot, TeXBotApplicationContext

# NOTE: A fabricated value, structured to satisfy the bot-token pattern:
# 24-26 characters, then 6, then 27-38.
VALID_BOT_TOKEN: Final[str] = "MTk4NjIyNDgzNDcxOTI1MjQ4.Cl2FMQ.ZnCjm1XVW7vRze4b7Cq4se7kKWs"  # noqa: S105

REQUIRED_SETTINGS_YAML: Final[str] = (
    f"discord:\n  bot-token: {VALID_BOT_TOKEN}\n  main-guild-id: 1234567890123456789\n"
)


@pytest.fixture(scope="module", autouse=True)
def _load_required_settings(tmp_path_factory: pytest.TempPathFactory) -> None:
    """
    Load a valid configuration before any cog is imported.

    Importing any cog loads every other one alongside it, several of which read the
    configuration as they are imported, so a valid configuration must already be loaded
    before the import can succeed at all.
    """
    CONFIG_FILE_PATH: Final[Path] = tmp_path_factory.mktemp("strike") / "tex-bot.yaml"
    CONFIG_FILE_PATH.write_text(REQUIRED_SETTINGS_YAML, encoding="utf-8")

    config.settings.reload(CONFIG_FILE_PATH)


class TestReportedMessageDestination:
    """Test case for the channel that reported messages are sent to."""

    @staticmethod
    def test_the_configured_channel_is_used(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """
        Test that a reported message is sent to the channel named within the settings.

        A "#discord" channel exists but is not the one configured, so finding it instead
        would mean the setting had been ignored.
        """
        CONFIG_FILE_PATH: Final[Path] = tmp_path / "tex-bot.yaml"
        CONFIG_FILE_PATH.write_text(
            f"{REQUIRED_SETTINGS_YAML}"
            "commands:\n"
            "  strike:\n"
            "    reported-message-destination-channel: mod-reports\n",
            encoding="utf-8",
        )
        settings_accessor: SettingsAccessor = SettingsAccessor()
        settings_accessor.reload(CONFIG_FILE_PATH)
        monkeypatch.setattr("cogs.strike.settings", settings_accessor)

        # NOTE: The cog is created without its constructor, & given a stand-in for the
        # running bot, so that no connection to Discord is needed.
        cog: StrikeContextCommandsCog = StrikeContextCommandsCog.__new__(
            StrikeContextCommandsCog
        )
        cog.bot = cast(
            "TeXBot",
            SimpleNamespace(
                main_guild=SimpleNamespace(text_channels=[SimpleNamespace(name="discord")])
            ),
        )

        error_messages: list[str] = []

        async def _command_send_error(_ctx: object, message: str) -> None:
            error_messages.append(message)

        monkeypatch.setattr(cog, "command_send_error", _command_send_error)

        asyncio.run(
            cog._send_message_to_committee(  # noqa: SLF001
                cast("TeXBotApplicationContext", None), cast("discord.Message", None)
            )
        )

        assert error_messages == [
            "Could not find the `#mod-reports` channel in the main guild!"
        ]


class _RecordingBot:
    """A stand-in for the running bot, recording whether it was told to shut down."""

    @override
    def __init__(self) -> None:
        """Initialise a running bot, within a server whose only channel is "#general"."""
        self.is_closed: bool = False
        self.user: None = None
        self.application_id: None = None
        self.main_guild: SimpleNamespace = SimpleNamespace(
            roles=[],
            text_channels=[SimpleNamespace(name="general")],
            audit_logs=self._audit_logs,
        )

    @classmethod
    async def _audit_logs(cls, **_kwargs: object) -> AsyncIterator[SimpleNamespace]:  # noqa: CAR150
        yield SimpleNamespace(target=SimpleNamespace(id=1), user=SimpleNamespace(id=2))

    @property
    async def committee_role(self) -> None:
        """Stand in for the "Committee" role, which is not needed by these tests."""

    async def close(self) -> None:
        """Record that TeX-Bot was told to shut down."""
        self.is_closed = True


class TestMissingManualModerationWarningChannel:
    """Test case for a manual-moderation warning channel that does not exist."""

    @staticmethod
    @pytest.fixture(autouse=True)
    def _configure_missing_channel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Set the warning location to a channel that does not exist."""
        CONFIG_FILE_PATH: Final[Path] = tmp_path / "tex-bot.yaml"
        CONFIG_FILE_PATH.write_text(
            f"{REQUIRED_SETTINGS_YAML}"
            "commands:\n"
            "  strike:\n"
            "    performed-manually-warning-location: no-such-channel\n",
            encoding="utf-8",
        )
        settings_accessor: SettingsAccessor = SettingsAccessor()
        settings_accessor.reload(CONFIG_FILE_PATH)
        monkeypatch.setattr("cogs.startup.settings", settings_accessor)
        monkeypatch.setattr("cogs.strike.settings", settings_accessor)

    @staticmethod
    def test_start_up_logs_an_error_without_shutting_down(
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test that TeX-Bot still starts up, so that the setting can be corrected."""
        bot: _RecordingBot = _RecordingBot()
        cog: StartupCog = StartupCog.__new__(StartupCog)
        cog.bot = cast("TeXBot", bot)

        with caplog.at_level(logging.INFO, logger="TeX-Bot"):
            asyncio.run(cog.on_ready())

        assert not bot.is_closed
        assert [
            record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR
        ] == [
            (
                "The channel 'no-such-channel' does not exist, so cannot be used "
                "as the location for sending manual-moderation warning messages"
            )
        ]
        assert "Ready!" in caplog.text

    @staticmethod
    def test_a_manual_action_logs_an_error_without_shutting_down(
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test that a manually applied action is reported as not having been tracked."""
        bot: _RecordingBot = _RecordingBot()
        cog: ManualModerationCog = ManualModerationCog.__new__(ManualModerationCog)
        cog.bot = cast("TeXBot", bot)

        asyncio.run(
            cog._confirm_manual_add_strike(  # noqa: SLF001
                strike_user=cast("discord.User", SimpleNamespace(id=1)),
                action=discord.AuditLogAction.kick,
            )
        )

        assert not bot.is_closed
        assert [record.levelno for record in caplog.records] == [logging.ERROR]
        assert "'no-such-channel' does not exist" in caplog.text
        assert "has not been tracked" in caplog.text
