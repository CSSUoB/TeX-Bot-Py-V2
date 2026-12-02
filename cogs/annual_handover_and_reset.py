"""Contains cog classes for annual handover and role reset functionality."""

__all__: Sequence[str] = (
    "AnnualRolesResetCommandCog",
    "AnnualYearChannelsIncrementCommandCog",
    "CommitteeHandoverCommandCog",
)

import logging
lazy import asyncio
lazy import datetime
lazy from collections.abc import Collection, Iterable, Mapping, Sequence
lazy from collections.abc import Set as AbstractSet
lazy from logging import Logger
lazy from typing import ClassVar, Final

import discord

from utils import CommandChecks, TeXBotBaseCog
lazy from config import settings
lazy from db.core.models import GroupMadeMember
lazy from utils import AllChannelTypes, TeXBotApplicationContext

logger: Final[Logger] = logging.getLogger("TeX-Bot")


class CommitteeHandoverCommandCog(TeXBotBaseCog):
    """Cog class that defines the "/committee-handover" command."""

    @discord.slash_command(
        name="committee-handover",
        description="Initiates the annual Discord handover procedure for new committee.",
    )
    @CommandChecks.check_interaction_user_has_committee_role
    @CommandChecks.check_interaction_user_in_main_guild
    async def committee_handover(self, ctx: TeXBotApplicationContext) -> None:
        """
        Definition & callback response of the "committee_handover" command.

        The "committee_handover" command runs the relevant handover methods
        which will perform the following actions:
        - Give the "Committee" role to any users that have the "Committee-Elect" role
        - Remove the "Committee-Elect" role from any user that has it
        - Remove the permissions for the "Committee-Elect" role
          from all channels except "#handover"

        To do this, TeX-Bot will need to hold a role above that of the "Committee" role.
        """
        # NOTE: Shortcut accessors are placed at the top of the function so that the exceptions they raise are displayed before any further errors may be sent
        main_guild: discord.Guild = self.bot.main_guild
        committee_role: discord.Role = await self.bot.committee_role
        committee_elect_role: discord.Role = await self.bot.committee_elect_role

        async with ctx.typing():
            initial_response: discord.Interaction | discord.WebhookMessage = await ctx.respond(
                content=":hourglass: Running handover procedures... :hourglass:"
            )
            logger.debug("Running the handover command...")

            HANDOVER_AUDIT_MESSAGE: Final[str] = (
                f'{ctx.user} used TeX-Bot slash-command: "/committee-handover"'
            )

            if main_guild.me.top_role.position < committee_role.position:
                logger.debug(
                    "Handover command aborted because the bot did not "
                    "hold a role above the committee role."
                )
                await initial_response.edit(
                    content=(
                        ":warning: This command requires TeX-Bot to hold a role higher than "
                        'that of the "Committee" role to perform this action.'
                        " Operation aborted. :warning:"
                    )
                )
                return

            category: discord.CategoryChannel
            for category in main_guild.categories:
                if (
                    "committee" not in category.name.lower()
                    or "archive" in category.name.lower()
                ):
                    continue

                await initial_response.edit(
                    content=(
                        f":hourglass: Updating channels in category: {category.name} "
                        ":hourglass:"
                    )
                )

                channel: AllChannelTypes
                for channel in category.channels:
                    logger.debug("Resetting channel permissions for channel: %s", channel)
                    await channel.set_permissions(committee_elect_role, overwrite=None)

            await initial_response.edit(
                content=(
                    ":hourglass: Giving committee users access to the #handover channel and "
                    'removing the "Committee" role... :hourglass:'
                )
            )

            handover_channel: discord.TextChannel | None = discord.utils.get(
                main_guild.text_channels, name="handover"
            )

            automod_role: discord.Role | None = discord.utils.get(
                main_guild.roles, name="Automod"
            )

            committee_member: discord.Member
            for committee_member in committee_role.members:
                if committee_member.bot:
                    continue

                if handover_channel:
                    logger.debug("Giving user: %s, access to #handover", committee_member)
                    await handover_channel.set_permissions(
                        committee_member, read_messages=True, send_messages=True
                    )

                logger.debug("Removing Committee role from user: %s", committee_member)
                await committee_member.remove_roles(
                    committee_role, reason=HANDOVER_AUDIT_MESSAGE
                )

                if automod_role and automod_role in committee_member.roles:
                    await committee_member.remove_roles(
                        automod_role, reason=HANDOVER_AUDIT_MESSAGE
                    )

            await initial_response.edit(
                content=(
                    ':hourglass: Giving committee-elect users the "Committee" role '
                    'and removing their "Committee-Elect" role... :hourglass:'
                )
            )

            committee_elect_member: discord.Member
            for committee_elect_member in committee_elect_role.members:
                if committee_elect_member.bot:
                    continue
                logger.debug("Giving user: %s, the committee role.", committee_elect_member)
                await committee_elect_member.add_roles(
                    committee_role, reason=HANDOVER_AUDIT_MESSAGE
                )

                logger.debug(
                    "Removing Committee-Elect role from user: %s", committee_elect_member
                )
                await committee_elect_member.remove_roles(
                    committee_elect_role, reason=HANDOVER_AUDIT_MESSAGE
                )

            await initial_response.edit(
                content=":white_check_mark: Handover procedure complete!"
            )


class AnnualRolesResetCommandCog(TeXBotBaseCog):
    """Cog class that defines the "/annual-roles-reset" command."""

    ACADEMIC_YEAR_ROLE_NAMES: Final[frozenset[str]] = frozenset(
        {
            "Foundation Year",
            "First Year",
            "Second Year",
            "Final Year",
            "Year In Industry",
            "Year Abroad",
            "PGT",
            "Student Rep",
        }
    )

    # NOTE: Holds a reference to each running background task so that it is not garbage collected before it finishes (see https://docs.python.org/3/library/asyncio-task.html#asyncio.create_task)
    _send_annual_reset_messages_tasks: ClassVar[set[asyncio.Task[None]]] = set()

    @discord.slash_command(
        name="annual-roles-reset",
        description="Removes the @Member role and academic year roles from all users.",
    )
    @CommandChecks.check_interaction_user_has_committee_role
    @CommandChecks.check_interaction_user_in_main_guild
    async def annual_roles_reset(self, ctx: TeXBotApplicationContext) -> None:
        """
        Definition & callback response of the "annual_roles_reset" command.

        The "annual_roles_reset" command removes the "Member" and academic year roles
        from any user that has them and subsequently deletes all instances of
        the GroupMadeMember database model.
        If the "SEND_ANNUAL_RESET_MESSAGES" setting is enabled, once the "Member" role
        has been removed, a direct message is sent in the background to every user that had it.
        """
        # NOTE: Shortcut accessors are placed at the top of the function so that the exceptions they raise are displayed before any further errors may be sent
        main_guild: discord.Guild = self.bot.main_guild
        member_role: discord.Role = await self.bot.member_role

        async with ctx.typing():
            initial_response: discord.Interaction | discord.WebhookMessage = await ctx.respond(
                content=":hourglass: Resetting membership and year roles... :hourglass:"
            )

            ROLE_RESET_AUDIT_MESSAGE: Final[str] = (
                f'{ctx.user} used TeX-Bot slash-command: "/annual-roles-reset"'
            )

            membership_dependent_roles: Mapping[str, discord.Role] = frozendict(
                {
                    role.name: role
                    for role in main_guild.roles
                    if role.name in settings["MEMBERSHIP_DEPENDENT_ROLES"]
                }
            )

            not_found_role_names: Collection[str] = settings[
                "MEMBERSHIP_DEPENDENT_ROLES"
            ] - set(membership_dependent_roles.keys())
            if not_found_role_names:
                logger.warning(
                    "Membership dependent roles %s were configured but could not be found.",
                    ", ".join(not_found_role_names),
                )

            former_members: Collection[discord.Member] = member_role.members

            member: discord.Member
            for member in former_members:
                await member.remove_roles(member_role, reason=ROLE_RESET_AUDIT_MESSAGE)

                await member.remove_roles(
                    *membership_dependent_roles.values(), reason=ROLE_RESET_AUDIT_MESSAGE
                )

            if settings["SEND_ANNUAL_RESET_MESSAGES"]:
                send_annual_reset_messages_task: asyncio.Task[None] = asyncio.create_task(
                    self._send_annual_reset_messages(ctx, former_members)
                )
                self._send_annual_reset_messages_tasks.add(send_annual_reset_messages_task)
                send_annual_reset_messages_task.add_done_callback(
                    self._on_send_annual_reset_messages_task_done
                )

            logger.debug("Removed Member role from all users.")
            await initial_response.edit(
                content=":hourglass: Removed Member role from all users..."
            )

            await GroupMadeMember._default_manager.all().adelete()

            await initial_response.edit(
                content=":hourglass: Deleted all members from the database..."
            )
            logger.debug("Deleted all members from the database.")

            year_roles: set[discord.Role] = {
                role
                for role_name in self.ACADEMIC_YEAR_ROLE_NAMES
                if (role := discord.utils.get(main_guild.roles, name=role_name))
            }

            await initial_response.edit(
                content=":hourglass: Removing all members from each year role... :hourglass:"
            )
            logger.debug("Found %d year roles to reset.", len(year_roles))

            year_role: discord.Role
            for year_role in year_roles:
                logger.debug("Removing all members from role: %s", year_role)
                year_role_member: discord.Member
                for year_role_member in year_role.members:
                    await year_role_member.remove_roles(
                        year_role, reason=ROLE_RESET_AUDIT_MESSAGE
                    )

            logger.debug("Execution of reset roles command complete.")
            await initial_response.edit(content=":white_check_mark: Role reset complete!")

    @classmethod
    def _on_send_annual_reset_messages_task_done(cls, task: asyncio.Task[None]) -> None:
        cls._send_annual_reset_messages_tasks.discard(task)

        if task.cancelled() or task.exception() is None:
            return

        logger.error(
            "Sending annual reset messages stopped early because of an unexpected error.",
            exc_info=task.exception(),
        )

    async def _send_annual_reset_messages(
        self, ctx: TeXBotApplicationContext, former_members: Iterable[discord.Member]
    ) -> None:
        """
        Send a direct message to each former member, thanking them & explaining how to renew.

        Progress is shown in a normal message, rather than the interaction response,
        because interaction responses can only be edited for 15 minutes.
        """
        former_members_to_message: Sequence[discord.Member] = [
            former_member for former_member in former_members if not former_member.bot
        ]
        if not former_members_to_message:
            logger.debug("No former members were found to send annual reset messages to.")
            return

        ANNUAL_RESET_MESSAGE: Final[str] = (
            f"Hey! Thanks for being a member of {self.bot.group_full_name} this past year! "
            ":tada:\n"
            "Memberships have now been reset for the new academic year, "
            f"so you no longer have the `@Member` role on the {self.bot.group_short_name} "
            "Discord server.\n"
            "If you're carrying on as a student, you can renew your membership"
            f"{
                f' at {settings["PURCHASE_MEMBERSHIP_URL"]}'
                if settings['PURCHASE_MEMBERSHIP_URL']
                else ''
            }, then use the `/make-member` command to get your `@Member` role back."
        )

        progress_message: discord.Message = await ctx.send(
            content=(
                ":hourglass: Sending annual reset messages to former members "
                f"(0/{len(former_members_to_message)})... :hourglass:"
            )
        )

        sent_messages_count: int = 0

        former_member_number: int
        former_member: discord.Member
        for former_member_number, former_member in enumerate(
            former_members_to_message, start=1
        ):
            try:
                await former_member.send(content=ANNUAL_RESET_MESSAGE)
            except discord.Forbidden:
                logger.info(
                    "Failed to open DM channel to user with ID: %s, "
                    "so no annual reset message was sent.",
                    former_member.id,
                )
            except discord.HTTPException as send_error:
                logger.warning(
                    "Failed to send annual reset message to user with ID: %s. %s",
                    former_member.id,
                    send_error,
                )
            else:
                sent_messages_count += 1

            if former_member_number % 10 == 0:
                await progress_message.edit(
                    content=(
                        ":hourglass: Sending annual reset messages to former members "
                        f"({former_member_number}/{len(former_members_to_message)})... "
                        ":hourglass:"
                    )
                )

            # NOTE: Spaces out the messages so that they are not all sent at once
            await asyncio.sleep(1)

        logger.debug(
            "Sent annual reset messages to %d/%d former members.",
            sent_messages_count,
            len(former_members_to_message),
        )
        await progress_message.edit(
            content=(
                ":white_check_mark: Sent annual reset messages to "
                f"{sent_messages_count}/{len(former_members_to_message)} former members"
                f"{
                    '. The rest could not be messaged, probably because their DMs are closed'
                    if sent_messages_count < len(former_members_to_message)
                    else ''
                }. :white_check_mark:"
            )
        )


class AnnualYearChannelsIncrementCommandCog(TeXBotBaseCog):
    """Cog class that defines the "/increment-year-channels" command."""

    # TODO: Move to config later  # noqa: FIX002
    FIRST_YEAR_MODULE_THREAD_NAMES: Final[AbstractSet[str]] = frozenset(
        {
            "Artificial Intelligence 1",
            "Computer Systems and Professional Practice",
            "Data Structures and Algorithms",
            "Mathematical and Logical Foundations of Computer Science",
            "Object Oriented Programming",
            "Theories of Computation",
        }
    )
    SECOND_YEAR_MODULE_THREAD_NAMES: Final[AbstractSet[str]] = frozenset(
        {
            "Artificial Intelligence 2",
            "Databases and Web Programming",
            "Functional Programming",
            "Operating Systems and Systems Programming",
            "Security and Networks",
            "Software Engineering for Global Challenges",
        }
    )
    FINAL_YEAR_MODULE_THREAD_NAMES: Final[AbstractSet[str]] = frozenset(
        {
            "Advanced Cryptography",
            "Advanced Functional Programming",
            "Advanced Networking",
            "Algorithms and Complexity",
            "Computer Vision and Imaging",
            "Computer-Aided Verification",
            "Dependable and Distributed Systems",
            "Evolutionary Computation",
            "Game Theory",
            "High Performance Computing",
            "Intelligent Data Analysis",
            "Intelligent Interactive Systems",
            "Intelligent Robotics",
            "Intelligent Software Engineering",
            "Machine Learning",
            "Mobile and Ubiquitous Computing",
            "Natural Language Processing",
            "Neural Computation",
            "Programming Language Principles, Design, and Implementation",
            "Security of Real-World Systems",
            "Teaching Computer Science in Schools",
        }
    )

    @staticmethod
    async def _create_module_threads(
        channel: discord.TextChannel,
        module_thread_names: AbstractSet[str],
        reason: str,
    ) -> None:
        """
        Create a public thread in the given channel for each module without one.

        A message linking to every newly created thread is then sent & pinned
        in the given channel.
        """
        created_module_threads: list[discord.Thread] = []

        module_thread_name: str
        for module_thread_name in sorted(module_thread_names):
            existing_thread: discord.Thread | None = discord.utils.get(
                channel.threads, name=module_thread_name
            )

            if existing_thread is not None:
                continue

            try:
                created_module_thread: discord.Thread = await channel.create_thread(
                    name=module_thread_name,
                    type=discord.ChannelType.public_thread,
                    auto_archive_duration=10080,
                    reason=reason,
                )
            except discord.HTTPException as http_exception_error:
                logger.warning(
                    'Failed to create "%s" thread in "%s" channel: %s',
                    module_thread_name,
                    channel.name,
                    http_exception_error,
                )
            else:
                created_module_threads.append(created_module_thread)

        if not created_module_threads:
            return

        try:
            module_thread_links_message: discord.Message = await channel.send(
                content=(
                    "## Module Threads"
                    f"\n{
                        '\n'.join(
                            f'- {module_thread.mention}'
                            for module_thread in created_module_threads
                        )
                    }"
                )
            )
        except discord.HTTPException as http_exception_error:
            logger.warning(
                'Failed to send module thread links message in "%s" channel: %s',
                channel.name,
                http_exception_error,
            )
            return

        try:
            await module_thread_links_message.pin(reason=reason)
        except discord.HTTPException as http_exception_error:
            logger.warning(
                'Failed to pin module thread links message in "%s" channel: %s',
                channel.name,
                http_exception_error,
            )

    @discord.slash_command(
        name="increment-year-channels",
        description="Increments the year channels, archiving and creating channels as needed.",
    )
    @CommandChecks.check_interaction_user_has_committee_role
    @CommandChecks.check_interaction_user_in_main_guild
    async def increment_year_channels(self, ctx: TeXBotApplicationContext) -> None:
        """
        Definition and callback response of the "increment_year_channels" command.

        The "increment_year_channels" command:
        - Archives the current "final-years" channel
        - Renames the current "second-years" channel to "final-years"
        - Creates a thread for each final-year module in the new "final-years" channel
        - Renames the current "first-years" channel to "second-years"
        - Creates a thread for each second-year module in the new "second-years" channel
        - Creates a new "first-years" channel
        - Creates a thread for each first-year module in the new "first-years" channel
        - Sends & pins a message in each channel linking to its newly created threads
        """
        # NOTE: Shortcut accessors are placed at the top of the function so that the exceptions they raise are displayed before any further errors may be sent
        main_guild: discord.Guild = self.bot.main_guild
        guest_role: discord.Role = await self.bot.guest_role
        INCREMENT_YEAR_CHANNELS_AUDIT_MESSAGE: Final[str] = (
            f'{ctx.user} used TeX-Bot slash-command: "/increment-year-channels"'
        )

        async with ctx.typing():
            initial_message: discord.Interaction | discord.WebhookMessage = await ctx.respond(
                content=":hourglass: Incrementing year channels... :hourglass:"
            )

            final_year_channel: discord.TextChannel | None = discord.utils.get(
                main_guild.text_channels, name="final-years"
            )

            if final_year_channel:
                await initial_message.edit(
                    content=':hourglass: Archiving "final-years" channel... :hourglass:'
                )
                archivist_role: discord.Role = await self.bot.archivist_role

                await final_year_channel.set_permissions(
                    guest_role, overwrite=None, reason=INCREMENT_YEAR_CHANNELS_AUDIT_MESSAGE
                )
                await final_year_channel.set_permissions(
                    archivist_role,
                    read_messages=True,
                    reason=INCREMENT_YEAR_CHANNELS_AUDIT_MESSAGE,
                )

                await final_year_channel.edit(
                    name=f"final-years-{datetime.datetime.now(tz=datetime.UTC).year}",
                    reason=INCREMENT_YEAR_CHANNELS_AUDIT_MESSAGE,
                )

                archived_category: discord.CategoryChannel | None = discord.utils.get(
                    main_guild.categories, name="Archived"
                )

                if archived_category:
                    await final_year_channel.edit(
                        category=archived_category,
                        sync_permissions=True,
                        reason=INCREMENT_YEAR_CHANNELS_AUDIT_MESSAGE,
                    )

            second_years_channel: discord.TextChannel | None = discord.utils.get(
                main_guild.text_channels, name="second-years"
            )

            if second_years_channel:
                await second_years_channel.edit(
                    name="final-years",
                    topic="Channel for final-years to chat and ask questions.",
                    reason=INCREMENT_YEAR_CHANNELS_AUDIT_MESSAGE,
                )

                await initial_message.edit(
                    content=':hourglass: Creating "final-years" threads... :hourglass:'
                )
                await self._create_module_threads(
                    channel=second_years_channel,
                    module_thread_names=self.FINAL_YEAR_MODULE_THREAD_NAMES,
                    reason=INCREMENT_YEAR_CHANNELS_AUDIT_MESSAGE,
                )

            first_year_channel: discord.TextChannel | None = discord.utils.get(
                main_guild.text_channels, name="first-years"
            )

            if first_year_channel:
                await first_year_channel.edit(
                    name="second-years",
                    topic="Channel for second-years to chat and ask questions.",
                    reason=INCREMENT_YEAR_CHANNELS_AUDIT_MESSAGE,
                )

                await initial_message.edit(
                    content=':hourglass: Creating "second-years" threads... :hourglass:'
                )
                await self._create_module_threads(
                    channel=first_year_channel,
                    module_thread_names=self.SECOND_YEAR_MODULE_THREAD_NAMES,
                    reason=INCREMENT_YEAR_CHANNELS_AUDIT_MESSAGE,
                )

            year_channels_category: discord.CategoryChannel | None = discord.utils.get(
                main_guild.categories, name="Year Chats"
            )

            await initial_message.edit(
                content=(
                    ':hourglass: Creating new "first-years" channel and setting permissions...'
                    ":hourglass:"
                )
            )

            new_first_years_channel: discord.TextChannel = (
                await main_guild.create_text_channel(
                    name="first-years",
                    topic="Channel for first-years to chat and ask questions.",
                    reason=INCREMENT_YEAR_CHANNELS_AUDIT_MESSAGE,
                )
            )

            if year_channels_category:
                await new_first_years_channel.edit(
                    category=year_channels_category,
                    sync_permissions=True,
                    position=0,
                    reason=INCREMENT_YEAR_CHANNELS_AUDIT_MESSAGE,
                )
            else:
                await new_first_years_channel.set_permissions(
                    guest_role,
                    read_messages=True,
                    send_messages=True,
                    reason=INCREMENT_YEAR_CHANNELS_AUDIT_MESSAGE,
                )

            await initial_message.edit(
                content=':hourglass: Creating "first-years" threads... :hourglass:'
            )
            await self._create_module_threads(
                channel=new_first_years_channel,
                module_thread_names=self.FIRST_YEAR_MODULE_THREAD_NAMES,
                reason=INCREMENT_YEAR_CHANNELS_AUDIT_MESSAGE,
            )

            await initial_message.edit(
                content=(
                    ":white_check_mark: Year channels were successfully incremented"
                    f"{
                        '. However, no "Year Chats" category was found.'
                        if not year_channels_category
                        else ''
                    }. :white_check_mark:"
                )
            )
