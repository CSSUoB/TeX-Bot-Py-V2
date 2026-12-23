"""Contains cog classes for viewing & changing TeX-Bot's configuration at run-time."""

import logging
lazy from collections.abc import Iterable, Mapping, Sequence
lazy from collections.abc import Set as AbstractSet
lazy from logging import Logger
lazy from typing import Final

import discord

import config
from config import (
    InvalidSettingsFileError,
    SettingsFileChangedError,
    SettingsFileNotFoundError,
    SettingsNotLoadedError,
    SettingsValidationError,
    UnknownSettingError,
)
from utils import CommandChecks, TeXBotBaseCog
lazy from config import ConfigReloadResult, ConfigSettingMetadata
lazy from utils import TeXBotApplicationContext, TeXBotAutocompleteContext

__all__: Sequence[str] = ("ConfigCommandsCog",)


logger: Final[Logger] = logging.getLogger("TeX-Bot")

MAXIMUM_LISTED_SETTINGS: Final[int] = 20

MAXIMUM_AUTOCOMPLETE_SUGGESTIONS: Final[int] = 25

MAXIMUM_MESSAGE_LENGTH: Final[int] = 2000

TRUNCATION_NOTICE: Final[str] = "\n...(truncated)"

_EMPTY_ERROR_DETAILS_BLOCK: Final[str] = "```\n\n```"

MANUAL_MODERATION_WARNING_LOCATION_SETTING_NAME: Final[str] = (
    "commands:strike:performed-manually-warning-location"
)

CHANNEL_SETTINGS_NAMES: Final[AbstractSet[str]] = {
    MANUAL_MODERATION_WARNING_LOCATION_SETTING_NAME,
    "commands:strike:reported-message-destination-channel",
}


def _truncated(message: str) -> str:
    if len(message) <= MAXIMUM_MESSAGE_LENGTH:
        return message

    return (
        message[: MAXIMUM_MESSAGE_LENGTH - len(TRUNCATION_NOTICE)].rstrip() + TRUNCATION_NOTICE
    )


def _with_error_details(message: str, configuration_error: object) -> str:
    AVAILABLE_LENGTH: Final[int] = (
        MAXIMUM_MESSAGE_LENGTH - len(message) - len(_EMPTY_ERROR_DETAILS_BLOCK)
    )

    error_details: str = str(configuration_error)

    if len(error_details) > AVAILABLE_LENGTH:
        error_details = (
            error_details[: max(AVAILABLE_LENGTH - len(TRUNCATION_NOTICE), 0)].rstrip()
            + TRUNCATION_NOTICE
        )

    return f"{message}```\n{error_details}\n```"


def _format_settings_list(settings_names: Iterable[str]) -> str:
    SORTED_SETTINGS_NAMES: Final[Sequence[str]] = sorted(settings_names)

    listed_settings_names: Sequence[str] = SORTED_SETTINGS_NAMES[:MAXIMUM_LISTED_SETTINGS]

    formatted_settings_list: str = "\n".join(
        f"- `{settings_name}`" for settings_name in listed_settings_names
    )

    REMAINING_COUNT: Final[int] = len(SORTED_SETTINGS_NAMES) - len(listed_settings_names)
    if REMAINING_COUNT > 0:
        formatted_settings_list += f"\n- _...and {REMAINING_COUNT} more_"

    return formatted_settings_list


def _format_restart_required_warning(restart_required_settings: AbstractSet[str]) -> str:
    if not restart_required_settings:
        return ""

    return (
        "\n\n:warning: **TeX-Bot must be restarted "
        "before the following take effect:**\n"
        f"{_format_settings_list(restart_required_settings)}"
    )


def _format_removed_section_notice(removed_section_name: str | None) -> str:
    if removed_section_name is None:
        return ""

    return (
        f"\n\n:information_source: The whole of **`{removed_section_name}`** was removed "
        "with it, because that section cannot be used without this setting."
    )


async def _autocomplete_get_settings_names(
    ctx: TeXBotAutocompleteContext,
) -> Sequence[discord.OptionChoice]:
    """
    Autocomplete callable that generates the configurable settings names, in order.

    NOTE: Defined at module level, because Pycord does not await a staticmethod
    referenced from within its own class body.
    """
    TYPED_VALUE: Final[str] = str(ctx.value).strip().lower() if ctx.value else ""

    MATCHING_SETTINGS_NAMES: Final[Sequence[str]] = [
        setting_name
        for setting_name in config.documented_setting_names()
        if TYPED_VALUE in setting_name.lower()
    ]

    return [
        discord.OptionChoice(name=setting_name, value=setting_name)
        for setting_name in MATCHING_SETTINGS_NAMES[:MAXIMUM_AUTOCOMPLETE_SUGGESTIONS]
    ]


class ConfigCommandsCog(TeXBotBaseCog):
    """Cog class that defines the "/config" command group & its call-back methods."""

    config: discord.SlashCommandGroup = discord.SlashCommandGroup(
        name="config",
        description="View & change TeX-Bot's configuration.",
    )

    @config.command(
        name="reload",
        description="Reload the configuration file, applying any changes made to it.",
    )
    @CommandChecks.check_interaction_user_has_committee_role
    @CommandChecks.check_interaction_user_in_main_guild
    async def reload(self, ctx: TeXBotApplicationContext) -> None:
        """
        Definition & callback response of the "config reload" command.

        Applies every change that does not need a restart, and lists those that do.
        """
        await ctx.defer(ephemeral=True)

        changed_settings: AbstractSet[str]
        restart_required_settings: AbstractSet[str]

        configuration_error: Exception
        try:
            changed_settings, restart_required_settings = config.reload_settings()
        except SettingsValidationError as configuration_error:
            logger.warning("Configuration reload rejected: %s", configuration_error)
            await ctx.respond(
                _with_error_details(
                    (
                        ":x: The configuration file was **not** loaded, "
                        "because it contains invalid settings. "
                        "No changes have been applied.\n"
                    ),
                    configuration_error,
                ),
                ephemeral=True,
            )
            return
        except (
            SettingsFileNotFoundError,
            InvalidSettingsFileError,
            OSError,
        ) as configuration_error:
            logger.warning("Configuration reload failed: %s", configuration_error)
            await ctx.respond(
                _with_error_details(
                    (
                        ":x: The configuration file could not be read, "
                        "so no changes have been applied.\n"
                    ),
                    configuration_error,
                ),
                ephemeral=True,
            )
            return

        if not changed_settings:
            await ctx.respond(
                ":information_source: The configuration file has not changed.",
                ephemeral=True,
            )
            return

        logger.info("Configuration reloaded: %s setting(s) changed.", len(changed_settings))

        response_message: str = (
            f":white_check_mark: Reloaded the configuration file. "
            f"{len(changed_settings)} setting(s) changed:\n"
            f"{_format_settings_list(changed_settings)}"
        )

        response_message += _format_restart_required_warning(restart_required_settings)

        if restart_required_settings and changed_settings - restart_required_settings:
            response_message += "\nEvery other change above has already been applied."

        await ctx.respond(response_message, ephemeral=True)

    @config.command(
        name="get",
        description="Show the current value of a single configuration setting.",
    )
    @discord.option(
        name="setting",
        description="The name of the setting to show.",
        input_type=str,
        autocomplete=_autocomplete_get_settings_names,
        required=True,
        parameter_name="setting_name",
    )
    @CommandChecks.check_interaction_user_has_committee_role
    @CommandChecks.check_interaction_user_in_main_guild
    async def get(self, ctx: TeXBotApplicationContext, setting_name: str) -> None:
        """
        Definition & callback response of the "config get" command.

        Shows what a single setting is currently set to, along with what it controls.
        """
        await ctx.defer(ephemeral=True)

        setting_metadata: ConfigSettingMetadata
        try:
            setting_metadata = config.setting_metadata(setting_name)
            CURRENT_VALUE: Final[object] = config.settings.as_flat_mapping().get(setting_name)
        except UnknownSettingError as unknown_setting_error:
            await self._respond_with_unknown_setting(ctx, unknown_setting_error)
            return
        except SettingsNotLoadedError:
            await ctx.respond(
                ":x: No configuration has been loaded, so no setting can be shown.",
                ephemeral=True,
            )
            return

        IS_SET_WITHIN_FILE: Final[bool] = config.settings.document.contains(
            setting_name.split(config.SETTING_NAME_SEPARATOR)
        )
        VALUES_AWAITING_RESTART: Final[Mapping[str, object]] = (
            config.settings.values_awaiting_restart
        )

        response_message: str = (
            f"## `{setting_name}`\n"
            f"{config.format_setting_value(CURRENT_VALUE, secret=setting_metadata.secret)}"
        )

        # NOTE: A value awaiting a restart runs with its start-up value, not its default.
        if (
            not IS_SET_WITHIN_FILE
            and CURRENT_VALUE is not None
            and setting_name not in VALUES_AWAITING_RESTART
        ):
            response_message += " _(default; not set within the configuration file)_"

        # NOTE: Compared with the file value, so a value awaiting a restart is not an edit.
        if config.settings.file_has_changed():
            response_message += config.format_file_difference(
                setting_name,
                config.settings.as_flat_file_mapping().get(setting_name),
                secret=setting_metadata.secret,
                file_path=config.settings.file_path,
            )

        if setting_name in VALUES_AWAITING_RESTART:
            response_message += (
                "\n\n:warning: The configuration file changes this to "
                f"{
                    config.format_setting_value(
                        VALUES_AWAITING_RESTART[setting_name], secret=setting_metadata.secret
                    )
                }, which will not take effect until TeX-Bot is restarted."
            )

        if setting_metadata.description:
            response_message += f"\n\n{setting_metadata.description}"

        if setting_metadata.requires_restart and setting_name not in VALUES_AWAITING_RESTART:
            response_message += (
                "\n\n:warning: Changing this setting requires TeX-Bot to be restarted."
            )

        await ctx.respond(_truncated(response_message), ephemeral=True)

    @config.command(
        name="set",
        description="Change a single configuration setting, then apply the change.",
    )
    @discord.option(
        name="setting",
        description="The name of the setting to change.",
        input_type=str,
        autocomplete=_autocomplete_get_settings_names,
        required=True,
        parameter_name="setting_name",
    )
    @discord.option(
        name="value",
        description="The new value, written exactly as it would be within the file.",
        input_type=str,
        required=True,
        min_length=1,
        max_length=1000,
        parameter_name="raw_value",
    )
    @CommandChecks.check_interaction_user_has_committee_role
    @CommandChecks.check_interaction_user_in_main_guild
    async def set(
        self, ctx: TeXBotApplicationContext, setting_name: str, raw_value: str
    ) -> None:
        """
        Definition & callback response of the "config set" command.

        Writes a single setting into the configuration file & applies it.
        """
        await ctx.defer(ephemeral=True)

        if self._names_missing_channel(setting_name, raw_value):
            await self._respond_with_missing_channel(ctx, setting_name)
            return

        reload_result: ConfigReloadResult
        try:
            setting_metadata: ConfigSettingMetadata = config.setting_metadata(setting_name)
            reload_result = config.set_setting(setting_name, raw_value)
        except UnknownSettingError as unknown_setting_error:
            await self._respond_with_unknown_setting(ctx, unknown_setting_error)
            return
        except SettingsFileChangedError:
            await self._respond_with_changed_file(ctx)
            return
        except SettingsValidationError as validation_error:
            await self._respond_with_rejected_change(ctx, setting_name, validation_error)
            return
        except (
            SettingsFileNotFoundError,
            InvalidSettingsFileError,
            OSError,
        ) as configuration_error:
            await self._respond_with_unusable_file(ctx, configuration_error)
            return

        FORMATTED_NEW_VALUE: Final[str] = config.format_setting_value(
            config.settings.as_flat_file_mapping()[setting_name],
            secret=setting_metadata.secret,
        )

        logger.info("Configuration setting %r changed via the /config command.", setting_name)

        await ctx.respond(
            (
                f":white_check_mark: Set **`{setting_name}`** to "
                f"{FORMATTED_NEW_VALUE}."
                f"{_format_restart_required_warning(reload_result.restart_required_settings)}"
            ),
            ephemeral=True,
        )

    @config.command(
        name="unset",
        description="Return a single configuration setting to its default value.",
    )
    @discord.option(
        name="setting",
        description="The name of the setting to return to its default value.",
        input_type=str,
        autocomplete=_autocomplete_get_settings_names,
        required=True,
        parameter_name="setting_name",
    )
    @CommandChecks.check_interaction_user_has_committee_role
    @CommandChecks.check_interaction_user_in_main_guild
    async def unset(self, ctx: TeXBotApplicationContext, setting_name: str) -> None:
        """
        Definition & callback response of the "config unset" command.

        Removes a single setting from the configuration file, returning it to its default.
        """
        await ctx.defer(ephemeral=True)

        reload_result: ConfigReloadResult | None
        try:
            setting_metadata: ConfigSettingMetadata = config.setting_metadata(setting_name)
            reload_result = config.unset_setting(setting_name)
        except UnknownSettingError as unknown_setting_error:
            await self._respond_with_unknown_setting(ctx, unknown_setting_error)
            return
        except SettingsFileChangedError:
            await self._respond_with_changed_file(ctx)
            return
        except SettingsValidationError as validation_error:
            await ctx.respond(
                _with_error_details(
                    (
                        f":x: **`{setting_name}`** was **not** removed, because the "
                        f"configuration would no longer be valid without it. "
                        f"Nothing has been changed.\n"
                    ),
                    validation_error,
                ),
                ephemeral=True,
            )
            return
        except (
            SettingsFileNotFoundError,
            InvalidSettingsFileError,
            OSError,
        ) as configuration_error:
            await self._respond_with_unusable_file(ctx, configuration_error)
            return

        if reload_result is None:
            await ctx.respond(
                (
                    f":information_source: **`{setting_name}`** is not set within the "
                    f"configuration file, so it is already using its default value."
                ),
                ephemeral=True,
            )
            return

        logger.info("Configuration setting %r removed via the /config command.", setting_name)

        await ctx.respond(
            (
                f":white_check_mark: Removed **`{setting_name}`**, "
                f"which has returned to its default value of "
                f"{
                    config.format_setting_value(
                        config.settings.as_flat_file_mapping()[setting_name],
                        secret=setting_metadata.secret,
                    )
                }."
                f"{
                    _format_removed_section_notice(
                        setting_metadata.required_by_optional_section
                    )
                }"
                f"{_format_restart_required_warning(reload_result.restart_required_settings)}"
            ),
            ephemeral=True,
        )

    def _names_missing_channel(self, setting_name: str, raw_value: str) -> bool:
        if setting_name not in CHANNEL_SETTINGS_NAMES:
            return False

        CHANNEL_NAME: Final[object] = config.parse_setting_value(setting_name, raw_value)

        if not CHANNEL_NAME:  # NOTE: Left for the settings validation to reject
            return False

        if (
            setting_name == MANUAL_MODERATION_WARNING_LOCATION_SETTING_NAME
            and CHANNEL_NAME == "DM"
        ):
            return False

        return discord.utils.get(self.bot.main_guild.text_channels, name=CHANNEL_NAME) is None

    @classmethod
    async def _respond_with_missing_channel(
        cls, ctx: TeXBotApplicationContext, setting_name: str
    ) -> None:
        logger.warning("Change to %r rejected: no text channel has that name.", setting_name)

        DM_HINT: Final[str] = (
            " Use `DM` (in capitals) to send the messages to DMs instead."
            if setting_name == MANUAL_MODERATION_WARNING_LOCATION_SETTING_NAME
            else ""
        )

        await ctx.respond(
            (
                f":x: **`{setting_name}`** was **not** changed, because no text channel "
                "in this server has that name. Nothing has been changed.\n"
                f"Write the channel's name exactly, without the `#`.{DM_HINT}"
            ),
            ephemeral=True,
        )

    @classmethod
    async def _respond_with_unknown_setting(
        cls, ctx: TeXBotApplicationContext, unknown_setting_error: UnknownSettingError
    ) -> None:
        await ctx.respond(
            (
                f":x: {unknown_setting_error}\n"
                "Choose a setting from the suggestions shown as you type."
            ),
            ephemeral=True,
        )

    @classmethod
    async def _respond_with_changed_file(cls, ctx: TeXBotApplicationContext) -> None:
        logger.info("A change was refused because the configuration file had been edited.")

        await ctx.respond(
            (
                ":x: The configuration file has been edited since TeX-Bot last loaded "
                "it, so nothing has been changed.\n"
                "Run `/config reload` to load those edits first, then try again."
            ),
            ephemeral=True,
        )

    @classmethod
    async def _respond_with_rejected_change(
        cls,
        ctx: TeXBotApplicationContext,
        setting_name: str,
        validation_error: SettingsValidationError,
    ) -> None:
        logger.warning("Change to %r rejected: %s", setting_name, validation_error)

        await ctx.respond(
            _with_error_details(
                (
                    f":x: **`{setting_name}`** was **not** changed, because that value is "
                    f"not valid. Nothing has been changed.\n"
                ),
                validation_error,
            ),
            ephemeral=True,
        )

    @classmethod
    async def _respond_with_unusable_file(
        cls, ctx: TeXBotApplicationContext, configuration_error: Exception
    ) -> None:
        logger.warning("Configuration file could not be used: %s", configuration_error)

        await ctx.respond(
            _with_error_details(
                (
                    ":x: The configuration file could not be read or written, "
                    "so nothing has been changed.\n"
                ),
                configuration_error,
            ),
            ephemeral=True,
        )
