"""Application of the logging configuration held within the settings."""

import logging
from typing import TYPE_CHECKING, NamedTuple

from discord_logging.handler import DiscordHandler

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from logging import Handler, Logger
    from typing import Final

    from ._schema import (
        DiscordAPILoggingSettings,
        DiscordChannelLoggingSettings,
        LoggingSettings,
    )


__all__: Sequence[str] = (
    "DISCORD_LOGGER_NAME",
    "LOGGER_NAME",
    "apply_logging_settings",
    "relay_start_up_error_to_discord_log_channel",
    "set_discord_log_channel_identity",
)


# NOTE: These hold logger names, not loggers, despite what CAR201 infers.
LOGGER_NAME: Final[str] = "TeX-Bot"  # noqa: CAR201

DISCORD_LOGGER_NAME: Final[str] = "discord"  # noqa: CAR201

DEFAULT_DISCORD_LOGGING_HANDLER_DISPLAY_NAME: Final[str] = "TeX-Bot"

logger: Final[Logger] = logging.getLogger(LOGGER_NAME)

discord_logger: Final[Logger] = logging.getLogger(DISCORD_LOGGER_NAME)


class _DiscordLogChannelIdentity(NamedTuple):
    """The name & avatar that logs are relayed into the Discord log channel under."""

    display_name: str
    avatar_url: str | None


_discord_log_channel_identity: _DiscordLogChannelIdentity = _DiscordLogChannelIdentity(
    display_name=DEFAULT_DISCORD_LOGGING_HANDLER_DISPLAY_NAME, avatar_url=None
)


def _remove_handlers_of_type(
    target_logger: Logger, handler_type: type, *, excluding: type | None = None
) -> None:
    existing_handler: Handler
    for existing_handler in tuple(target_logger.handlers):
        HANDLER_IS_EXCLUDED: bool = excluding is not None and isinstance(
            existing_handler, excluding
        )
        if isinstance(existing_handler, handler_type) and not HANDLER_IS_EXCLUDED:
            target_logger.removeHandler(existing_handler)
            existing_handler.close()


def _apply_console_logging_settings(logging_settings: LoggingSettings) -> None:
    # NOTE: `FileHandler` subclasses `StreamHandler`.
    _remove_handlers_of_type(logger, logging.StreamHandler, excluding=logging.FileHandler)

    console_logging_handler: Handler = logging.StreamHandler()
    console_logging_handler.setLevel(logging_settings.console.log_level)
    console_logging_handler.setFormatter(
        logging.Formatter("{asctime} | {name} | {levelname:^8} - {message}", style="{")
    )

    logger.addHandler(console_logging_handler)
    logger.propagate = False


def _apply_discord_channel_logging_settings(logging_settings: LoggingSettings) -> None:
    _remove_handlers_of_type(logger, DiscordHandler)

    DISCORD_CHANNEL_LOGGING_SETTINGS: Final[DiscordChannelLoggingSettings | None] = (
        logging_settings.discord_channel
    )
    if DISCORD_CHANNEL_LOGGING_SETTINGS is None:
        logger.debug(
            "No Discord log-channel webhook-URL was set, "
            "so error logs will not be sent to a Discord log-channel."
        )
        return

    discord_channel_logging_handler: Handler = DiscordHandler(
        service_name=_discord_log_channel_identity.display_name,
        webhook_url=str(DISCORD_CHANNEL_LOGGING_SETTINGS.webhook_url),
        avatar_url=_discord_log_channel_identity.avatar_url,
    )
    discord_channel_logging_handler.setLevel(DISCORD_CHANNEL_LOGGING_SETTINGS.log_level)
    discord_channel_logging_handler.setFormatter(
        logging.Formatter("{levelname} | {message}", style="{")
    )

    logger.addHandler(discord_channel_logging_handler)


def _apply_lowest_destination_log_level(logging_settings: LoggingSettings) -> None:
    LOG_LEVEL_NUMBERS: Final[Mapping[str, int]] = logging.getLevelNamesMapping()

    lowest_log_level: int = LOG_LEVEL_NUMBERS[logging_settings.console.log_level]

    if logging_settings.discord_channel is not None:
        lowest_log_level = min(
            lowest_log_level, LOG_LEVEL_NUMBERS[logging_settings.discord_channel.log_level]
        )

    logger.setLevel(lowest_log_level)


def _apply_discord_api_logging_settings(logging_settings: LoggingSettings) -> None:
    _remove_handlers_of_type(discord_logger, logging.FileHandler)

    DISCORD_API_LOGGING_SETTINGS: Final[DiscordAPILoggingSettings] = (
        logging_settings.discord_api
    )
    if not DISCORD_API_LOGGING_SETTINGS.enabled:
        # NOTE: Stops records at the old level reaching the root logger.
        discord_logger.setLevel(logging.NOTSET)
        discord_logger.propagate = True
        return

    discord_api_logging_handler: Handler = logging.FileHandler(
        filename=DISCORD_API_LOGGING_SETTINGS.file_name, encoding="utf-8", mode="a"
    )
    discord_api_logging_handler.setFormatter(
        logging.Formatter("{asctime}:{levelname}:{name}: {message}", style="{")
    )

    discord_logger.setLevel(DISCORD_API_LOGGING_SETTINGS.log_level)
    discord_logger.addHandler(discord_api_logging_handler)
    discord_logger.propagate = False


def set_discord_log_channel_identity(display_name: str, avatar_url: str | None) -> None:
    """
    Relay every log sent into the Discord log channel under the given name & avatar.

    Called once TeX-Bot has logged in, when its own name & avatar become known.
    """
    global _discord_log_channel_identity  # noqa: PLW0603

    _discord_log_channel_identity = _DiscordLogChannelIdentity(
        display_name=display_name, avatar_url=avatar_url
    )

    existing_handler: Handler
    for existing_handler in logger.handlers:
        if not isinstance(existing_handler, DiscordHandler):
            continue

        existing_handler.service_name = display_name
        existing_handler.avatar_url = avatar_url


def relay_start_up_error_to_discord_log_channel(
    start_up_error: Exception, webhook_url: str
) -> None:
    """
    Send an error that stopped TeX-Bot from starting up to the Discord log channel.

    Uses its own handler, because logging is not set up yet when the configuration is
    invalid.
    """
    start_up_error_handler: Handler = DiscordHandler(
        service_name=_discord_log_channel_identity.display_name,
        webhook_url=webhook_url,
        avatar_url=_discord_log_channel_identity.avatar_url,
        rate_limit_retry=False,  # NOTE: So an unreachable webhook cannot delay start-up failing
        discord_timeout=3,
    )
    start_up_error_handler.setFormatter(
        logging.Formatter("{levelname} | {message}", style="{")
    )

    try:
        start_up_error_handler.handle(
            logging.makeLogRecord(
                {
                    "name": LOGGER_NAME,
                    "levelno": logging.ERROR,
                    "levelname": "ERROR",
                    "msg": str(start_up_error),
                }
            )
        )
    finally:
        start_up_error_handler.close()


def apply_logging_settings(logging_settings: LoggingSettings) -> None:
    """Apply the given logging settings, replacing any handlers added by an earlier call."""
    _apply_console_logging_settings(logging_settings)
    _apply_lowest_destination_log_level(logging_settings)
    _apply_discord_channel_logging_settings(logging_settings)
    _apply_discord_api_logging_settings(logging_settings)
