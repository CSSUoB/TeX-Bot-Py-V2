"""
Contains settings values and import & setup functions.

Settings are loaded from the `tex-bot-deployment.yaml` deployment configuration file.
"""

import importlib
import logging
from typing import TYPE_CHECKING, NamedTuple

from pydantic import TypeAdapter, ValidationError

from exceptions import (
    ImproperlyConfiguredError,
    InvalidSettingsFileError,
    SettingsFileChangedError,
    SettingsFileNotFoundError,
    SettingsNotLoadedError,
    SettingsValidationError,
    UnknownSettingError,
)

from ._accessor import SettingsAccessor
from ._document import SettingsDocument, get_settings_file_path
from ._editor import (
    SETTING_NAME_SEPARATOR,
    documented_setting_names,
    format_file_difference,
    format_setting_value,
    parse_setting_value,
    setting_metadata,
    validated_document_with_setting_removed,
    validated_document_with_setting_set,
)
from ._logging import (
    apply_logging_settings,
    relay_start_up_error_to_discord_log_channel,
    set_discord_log_channel_identity,
)
from ._messages import MessagesAccessor
from ._schema import ConfigSettingMetadata, DiscordWebhookURL, get_settings_metadata

if TYPE_CHECKING:
    from collections.abc import Sequence
    from collections.abc import Set as AbstractSet
    from logging import Logger
    from pathlib import Path
    from typing import Final


__all__: Sequence[str] = (
    "SETTING_NAME_SEPARATOR",
    "ConfigReloadResult",
    "ConfigSettingMetadata",
    "InvalidSettingsFileError",
    "SettingsDocument",
    "SettingsFileChangedError",
    "SettingsFileNotFoundError",
    "SettingsNotLoadedError",
    "SettingsValidationError",
    "UnknownSettingError",
    "documented_setting_names",
    "format_file_difference",
    "format_setting_value",
    "get_settings_file_path",
    "get_settings_metadata",
    "messages",
    "parse_setting_value",
    "reload_settings",
    "run_setup",
    "set_discord_log_channel_identity",
    "set_setting",
    "setting_metadata",
    "settings",
    "unset_setting",
)


logger: Final[Logger] = logging.getLogger("TeX-Bot")

settings: Final[SettingsAccessor] = SettingsAccessor()

messages: Final[MessagesAccessor] = MessagesAccessor()


class ConfigReloadResult(NamedTuple):
    """The outcome of reloading the deployment configuration file."""

    changed_settings: AbstractSet[str]
    restart_required_settings: AbstractSet[str]


def reload_settings(file_path: Path | None = None) -> ConfigReloadResult:
    """
    Reload the deployment configuration file, applying any settings that have changed.

    Returns the changed settings, and which of them need a restart to take effect.
    """
    CHANGED_SETTINGS: Final[AbstractSet[str]] = settings.reload(file_path)

    if any(changed_setting.startswith("logging:") for changed_setting in CHANGED_SETTINGS):
        apply_logging_settings(settings.logging)

    return ConfigReloadResult(
        changed_settings=CHANGED_SETTINGS,
        # NOTE: A setting changed back to its start-up value needs no restart.
        restart_required_settings=frozenset(
            CHANGED_SETTINGS & settings.values_awaiting_restart.keys()
        ),
    )


def _loaded_document() -> SettingsDocument | None:
    return settings.document if settings.is_loaded else None


def set_setting(setting_name: str, raw_value: str) -> ConfigReloadResult:
    """
    Change a single setting within the configuration file, then apply the change.

    Nothing is written if the new value is invalid, or if the file has been edited by hand
    since it was last loaded.
    """
    UPDATED_DOCUMENT: Final[SettingsDocument] = validated_document_with_setting_set(
        setting_name, parse_setting_value(setting_name, raw_value), _loaded_document()
    )

    UPDATED_DOCUMENT.write()

    return reload_settings(UPDATED_DOCUMENT.file_path)


def unset_setting(setting_name: str) -> ConfigReloadResult | None:
    """
    Remove a single setting from the configuration file, then apply its removal.

    Returns `None` if the setting was not in the file. Removing a setting that an optional
    section needs (such as `logging:discord-channel:webhook-url`) removes that section.
    """
    UPDATED_DOCUMENT: Final[SettingsDocument | None] = validated_document_with_setting_removed(
        setting_name, _loaded_document()
    )

    if UPDATED_DOCUMENT is None:
        return None

    UPDATED_DOCUMENT.write()

    return reload_settings(UPDATED_DOCUMENT.file_path)


def _webhook_url_written_within_file() -> str | None:
    """Return the webhook URL from the file itself, for use when the settings are invalid."""
    try:
        raw_settings: object = SettingsDocument.load().raw
    except SettingsFileNotFoundError, InvalidSettingsFileError, OSError:
        return None

    key: str
    for key in ("logging", "discord-channel", "webhook-url"):
        if not isinstance(raw_settings, dict):
            return None

        raw_settings = raw_settings.get(key)

    try:
        return str(TypeAdapter(DiscordWebhookURL).validate_python(raw_settings))
    except ValidationError:
        return None


def run_setup() -> None:
    """
    Execute the setup functions required before TeX-Bot can be run.

    A configuration error that stops start-up is also sent to the Discord log channel.
    """
    settings_validation_error: SettingsValidationError
    try:
        reload_settings()
    except SettingsValidationError as settings_validation_error:
        UNVALIDATED_WEBHOOK_URL: Final[str | None] = _webhook_url_written_within_file()
        if UNVALIDATED_WEBHOOK_URL is not None:
            relay_start_up_error_to_discord_log_channel(
                settings_validation_error, UNVALIDATED_WEBHOOK_URL
            )
        raise

    messages_error: ImproperlyConfiguredError
    try:
        messages.reload()
    except ImproperlyConfiguredError as messages_error:
        if settings.logging.discord_channel is not None:
            relay_start_up_error_to_discord_log_channel(
                messages_error, str(settings.logging.discord_channel.webhook_url)
            )
        raise

    logger.debug("Begin database setup")

    importlib.import_module("db")
    importlib.import_module("django.core.management").call_command("migrate")

    logger.debug("Database setup completed")
