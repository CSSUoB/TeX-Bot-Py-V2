"""Contains cog classes for SU platform access cookie authorisation check interactions."""

__all__: Sequence[str] = (
    "CheckSUPlatformAuthorisationCommandCog",
    "CheckSUPlatformAuthorisationTaskCog",
)

import logging
from enum import Enum
from typing import override
lazy import datetime
lazy from collections.abc import Iterable, Sequence
lazy from collections.abc import Set as AbstractSet
lazy from logging import Logger
lazy from typing import Final, Literal

import discord
from discord.ext import tasks
lazy import bs4

from config import settings
from utils import CommandChecks, TeXBotBaseCog
from utils.error_capture_decorators import capture_guild_does_not_exist_error
lazy from utils import TeXBot, TeXBotApplicationContext
lazy from utils.msl import fetch_url_content_with_session, msl_is_configured

logger: Final[Logger] = logging.getLogger("TeX-Bot")


SU_PLATFORM_PROFILE_URL: Final[str] = "https://guildofstudents.com/profile"
SU_PLATFORM_ORGANISATION_URL: Final[str] = "https://www.guildofstudents.com/organisation/admin"


class SUPlatformAccessCookieStatus(Enum):
    """Enum class defining the status of the SU Platform Access Cookie."""

    INVALID = (
        logging.WARNING,
        (
            "The SU platform access cookie is not associated with any MSL user, "
            "meaning it is invalid or expired."
        ),
    )
    VALID = (
        logging.WARNING,
        (
            "The SU platform access cookie is associated with a valid MSL user, "
            "but is not an admin to any MSL organisations."
        ),
    )
    AUTHORISED = (
        logging.INFO,
        (
            "The SU platform access cookie is associated with a valid MSL user and "
            "has access to at least one MSL organisation."
        ),
    )


class CheckSUPlatformAuthorisationBaseCog(TeXBotBaseCog):
    """Cog class that defines the base functionality for cookie authorisation checks."""

    async def get_su_platform_access_cookie_status(self) -> SUPlatformAccessCookieStatus:
        """Retrieve the current validity status of the SU platform access cookie."""
        response_object: bs4.BeautifulSoup = bs4.BeautifulSoup(
            await fetch_url_content_with_session(SU_PLATFORM_PROFILE_URL), "html.parser"
        )
        page_title: bs4.Tag | bs4.NavigableString | None = response_object.find("title")
        if not page_title or "Login" in str(page_title):
            return SUPlatformAccessCookieStatus.INVALID

        organisation_admin_url: str = (
            f"{SU_PLATFORM_ORGANISATION_URL}/{settings.community_group.msl.organisation_id}"
        )
        response_html: str = await fetch_url_content_with_session(organisation_admin_url)

        if "admin tools" in response_html.lower():
            return SUPlatformAccessCookieStatus.AUTHORISED

        if "you do not have any permissions for this organisation" in response_html.lower():
            return SUPlatformAccessCookieStatus.VALID

        logger.warning(
            "Unexpected response when checking SU platform access cookie authorisation."
        )
        return SUPlatformAccessCookieStatus.INVALID

    async def get_su_platform_organisations(self) -> Iterable[str]:
        """Retrieve the MSL organisations the current SU platform cookie has access to."""
        response_object: bs4.BeautifulSoup = bs4.BeautifulSoup(
            await fetch_url_content_with_session(SU_PLATFORM_PROFILE_URL), "html.parser"
        )

        page_title: bs4.Tag | bs4.NavigableString | None = response_object.find("title")

        if not page_title:
            logger.warning(
                "Profile page returned no content when checking "
                "SU platform access cookie's authorisation."
            )
            return ()

        if "Login" in str(page_title):
            logger.warning(
                "Authentication redirected to login page. "
                "SU platform access cookie is invalid or expired."
            )
            return ()

        profile_section_html: bs4.Tag | bs4.NavigableString | None = response_object.find(
            "div", {"id": "profile_main"}
        )

        if profile_section_html is None:
            logger.warning(
                "Couldn't find the profile section of the user "
                "when scraping the SU platform's website HTML."
            )
            logger.debug("Retrieved HTML: %s", response_object.text)
            return ()

        user_name: bs4.Tag | bs4.NavigableString | int | None = profile_section_html.find("h1")

        if not isinstance(user_name, bs4.Tag):
            logger.warning(
                "Found user profile on the SU platform but couldn't find their name."
            )
            logger.debug("Retrieved HTML: %s", response_object.text)
            return ()

        parsed_html: bs4.Tag | bs4.NavigableString | None = response_object.find(
            "ul", {"id": "ulOrgs"}
        )

        if parsed_html is None or isinstance(parsed_html, bs4.NavigableString):
            NO_ADMIN_TABLE_MESSAGE: Final[str] = (
                f"Failed to retrieve the admin table for user: {user_name.string}. "
                "Please check you have used the correct SU platform access token!"
            )
            logger.warning(NO_ADMIN_TABLE_MESSAGE)
            return ()

        organisations: Iterable[str] = [
            list_item.get_text(strip=True) for list_item in parsed_html.find_all("li")
        ]

        logger.debug(
            "SU platform access cookie has admin authorisation to: %s as user %s",
            organisations,
            user_name.text,
        )

        return organisations


class CheckSUPlatformAuthorisationCommandCog(CheckSUPlatformAuthorisationBaseCog):
    """Cog class that defines the "/check-su-platform-authorisation" command."""

    @discord.slash_command(
        name="check-su-platform-authorisation",
        description="Checks the authorisation held by the SU platform access cookie.",
    )
    @CommandChecks.check_interaction_user_has_committee_role
    @CommandChecks.check_interaction_user_in_main_guild
    @CommandChecks.check_msl_auth_cookie_is_set
    async def check_su_platform_authorisation(self, ctx: TeXBotApplicationContext) -> None:
        """
        Definition of the "check_su_platform_authorisation" command.

        The "check_su_platform_authorisation" command will retrieve the profile for the user.
        The profile page will contain the user's name and a list of the MSL organisations
        the user has administrative access to.
        """
        await ctx.defer(ephemeral=True)

        async with ctx.typing():
            su_platform_access_cookie_organisations: AbstractSet[str] = set(
                await self.get_su_platform_organisations()
            )

            await ctx.followup.send(
                content=(
                    "No MSL organisations are available to the SU platform access cookie. "
                    "Please check the logs for errors."
                    if not su_platform_access_cookie_organisations
                    else (
                        f"SU Platform Access Cookie has access to the following "
                        "MSL Organisations:"
                        f"\n{
                            ',\n'.join(
                                organisation
                                for organisation in su_platform_access_cookie_organisations
                            )
                        }"
                    )
                ),
                ephemeral=True,
            )


class CheckSUPlatformAuthorisationTaskCog(CheckSUPlatformAuthorisationBaseCog):
    """Cog class defining a repeated task for checking SU platform access cookie."""

    @override
    def __init__(self, bot: TeXBot) -> None:
        """Start all task managers when this cog is initialised."""
        self._last_su_platform_access_cookie_warning: (
            tuple[
                Literal[
                    SUPlatformAccessCookieStatus.INVALID, SUPlatformAccessCookieStatus.VALID
                ],
                datetime.datetime,
            ]
            | None
        ) = None

        if settings.community_group.msl.auto_cookie_checking.enabled:
            _ = self.su_platform_access_cookie_check_task.start()

        super().__init__(bot)

    @override
    def cog_unload(self) -> None:
        """
        Unload-hook that ends all running tasks whenever the tasks cog is unloaded.

        This may be run dynamically or when the bot closes.
        """
        self.su_platform_access_cookie_check_task.cancel()

    @tasks.loop(
        seconds=settings.community_group.msl.auto_cookie_checking.interval.total_seconds()
    )
    @capture_guild_does_not_exist_error
    async def su_platform_access_cookie_check_task(self) -> None:
        """
        Definition of the repeated background task that checks the SU platform access cookie.

        The task will check if the cookie is valid and if it is, it will retrieve the
        MSL organisations the cookie has access to.
        A repeated warning for the same status is only logged once
        community-group:msl:auto-cookie-checking:warning-cooldown has passed
        since the last one.
        """
        if not msl_is_configured():
            logger.debug(
                "Skipping SU platform access cookie check task, "
                "because TeX-Bot has not been fully set up to access your group's MSL website."
            )
            return

        logger.debug("Running SU platform access cookie check task...")

        su_platform_access_cookie_status: SUPlatformAccessCookieStatus = (
            await self.get_su_platform_access_cookie_status()
        )

        if (
            su_platform_access_cookie_status is SUPlatformAccessCookieStatus.AUTHORISED
            and self._last_su_platform_access_cookie_warning is not None
        ):
            logger.info("The SU platform access cookie is working again.")
            self._last_su_platform_access_cookie_warning = None

        if (
            self._last_su_platform_access_cookie_warning is not None
            and su_platform_access_cookie_status
            is self._last_su_platform_access_cookie_warning[0]
            and discord.utils.utcnow() - self._last_su_platform_access_cookie_warning[1]
            < settings.community_group.msl.auto_cookie_checking.warning_cooldown
        ):
            logger.debug(
                "Repeated SU platform access cookie warning suppressed by cooldown: %s",
                su_platform_access_cookie_status.value[1],
            )
            return

        logger.log(
            level=su_platform_access_cookie_status.value[0],
            msg=su_platform_access_cookie_status.value[1],
        )

        if su_platform_access_cookie_status is not SUPlatformAccessCookieStatus.AUTHORISED:
            self._last_su_platform_access_cookie_warning = (
                su_platform_access_cookie_status,
                discord.utils.utcnow(),
            )

    @su_platform_access_cookie_check_task.before_loop
    async def before_tasks(self) -> None:
        """Pre-execution hook, preventing any tasks from executing before the bot is ready."""
        await self.bot.wait_until_ready()
