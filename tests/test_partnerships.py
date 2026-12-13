import asyncio
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import discord  # noqa: E402

import dc_common  # noqa: E402
import partnerships as P  # noqa: E402
from manager_logs import LogMirror  # noqa: E402


class Cfg:
    partner_category = "place for partnerships"
    partner_create_channel = "create-partnership"
    partner_req_channel = "partnership-requirements"
    partner_create_channel_id = 0
    partner_req_channel_id = 0
    partner_role = "Partnerships Manager"
    partner_role_id = 0


def make_channel(name, category=None, topic=None, cls=discord.TextChannel):
    ch = MagicMock(spec=cls)
    ch.name, ch.category, ch.topic = name, category, topic
    ch.id = abs(hash(name)) % 10**9
    ch.mention = f"<#{ch.id}>"
    return ch


def make_category(name):
    c = MagicMock(spec=discord.CategoryChannel)
    c.name = name
    return c


def make_role(name, rid=555):
    r = MagicMock(spec=discord.Role)
    r.name, r.id, r.mention = name, rid, f"<@&{rid}>"
    r.is_default.return_value = False
    return r


def make_msg(author_id, content):
    m = MagicMock()
    m.author.id, m.content, m.embeds = author_id, content, []
    m.edit, m.delete = AsyncMock(), AsyncMock()
    return m


def history_of(msgs_newest_first):
    async def gen(limit=None, **kw):
        for m in msgs_newest_first:
            yield m
    return gen


class CommonTests(unittest.TestCase):
    def test_requirements_fit_discord_limit_and_keep_all_text(self):
        parts = P.render_requirements(None, None)
        self.assertTrue(all(0 < len(p) <= 2000 for p in parts), [len(p) for p in parts])
        joined = "\n".join(parts)
        for needle in ("# **🤝 Wymagania dotyczące partnerstw – HackerOS**", "## **📋 Wymagania**",
                       "8. **Zaangażowanie**", "## **📩 Jak zgłosić się do partnerstwa?**",
                       "## **⚖️ Zasady partnerstwa**", "## **🏆 Co oferujemy partnerom?**",
                       "Promocję ciekawych projektów i społeczności.",
                       "`#create-partnership`", "**@Partnerships Manager**"):
            self.assertIn(needle, joined)
        self.assertTrue(parts[0].startswith("# **🤝"))

    def test_requirements_every_message_starts_at_a_heading(self):
        for p in P.render_requirements(None, None):
            self.assertRegex(p, r"^#{1,2} ")

    def test_requirements_mentions_when_targets_exist(self):
        ch, role = make_channel("create-partnership"), make_role("Partnerships Manager", 42)
        joined = "\n".join(P.render_requirements(ch, role))
        self.assertIn(ch.mention, joined)
        self.assertIn("**<@&42>**", joined)
        self.assertNotIn("`#create-partnership`", joined)
        self.assertNotIn("@Partnerships Manager", joined)

    def test_split_sections_long_section(self):
        text = "# T\n" + "\n".join(f"line {i} " + "x" * 80 for i in range(100))
        parts = dc_common.split_sections(text)
        self.assertTrue(all(len(p) <= 1900 for p in parts))
        self.assertGreater(len(parts), 1)

    def test_parse_members(self):
        self.assertEqual(P.parse_members("150"), 150)
        self.assertEqual(P.parse_members("1 200"), 1200)
        self.assertEqual(P.parse_members("ok. 20+"), 20)
        self.assertIsNone(P.parse_members("dużo"))
        self.assertIsNone(P.parse_members(""))

    def test_channel_slug_and_owner(self):
        self.assertEqual(P.channel_slug("Żółw Ninja!"), "w-ninja")
        self.assertEqual(P.channel_slug("###"), "user")
        ch = make_channel("t", topic=f"{P.TOPIC_PREFIX} | owner:123")
        self.assertEqual(P.ticket_owner(ch), 123)
        self.assertIsNone(P.ticket_owner(make_channel("x", topic="owner:123")))
        self.assertIsNone(P.ticket_owner(make_channel("x", topic=None)))

    def test_invite_regex(self):
        for url in ("https://discord.gg/abc-DEF1", "discord.com/invite/abc", "http://discordapp.com/invite/x1"):
            self.assertTrue(P.INVITE_RE.search(url), url)
        self.assertFalse(P.INVITE_RE.search("https://example.com/abc"))

    def test_find_channel_in_decorated_category(self):
        cat = make_category("🤝｜Place for Partnerships")
        a = make_channel("📩｜create-partnership", cat)
        b = make_channel("partnership-requirements", cat)
        g = MagicMock(spec=discord.Guild)
        g.text_channels, g.categories = [b, a], [cat]
        self.assertIs(dc_common.find_channel(g, "place for partnerships", "create-partnership"), a)
        self.assertIs(dc_common.find_channel(g, "place for partnerships", "partnership-requirements"), b)
        self.assertIs(dc_common.find_category(g, "place for partnerships"), cat)
        r = make_role("🤝 Partnerships Manager")
        g.roles = [r]
        self.assertIs(dc_common.find_role(g, "Partnerships Manager"), r)

    def test_panel_embed_digest_stable_and_footer_parsable(self):
        e1, e2 = P.panel_embed("<#1>"), P.panel_embed("<#1>")
        self.assertEqual(e1.footer.text, e2.footer.text)
        self.assertTrue(P.PANEL_RE.search(e1.footer.text))
        self.assertNotEqual(P.PANEL_RE.search(e1.footer.text)[1], P.PANEL_RE.search(P.panel_embed("<#2>").footer.text)[1])


class RequirementsChannelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.guild = MagicMock(spec=discord.Guild)
        self.guild.roles = []
        cat = make_category("place for partnerships")
        self.guild.text_channels = []
        self.guild.categories = [cat]
        self.chan = make_channel("partnership-requirements", cat)
        self.chan.guild = self.guild
        self.chan.send = AsyncMock()
        self.svc = P.PartnershipService(MagicMock(), Cfg(), lambda m: None)
        self.want = P.render_requirements(None, None)

    async def test_posts_when_empty(self):
        self.chan.history = history_of([])
        res = await self.svc.ensure_requirements(self.chan, MagicMock(id=1))
        self.assertIn("opublikowane", res)
        self.assertEqual([c.kwargs["content"] for c in self.chan.send.await_args_list], self.want)
        for c in self.chan.send.await_args_list:
            self.assertEqual(c.kwargs["allowed_mentions"].roles, False)   # brak pingów

    async def test_idempotent_when_up_to_date(self):
        mine = [make_msg(1, t) for t in self.want]
        self.chan.history = history_of(list(reversed(mine)))              # history jest od najnowszych
        res = await self.svc.ensure_requirements(self.chan, MagicMock(id=1))
        self.assertEqual(res, "wymagania aktualne")
        self.chan.send.assert_not_awaited()
        for m in mine:
            m.edit.assert_not_awaited()
            m.delete.assert_not_awaited()

    async def test_edits_in_place_and_ignores_foreign_messages(self):
        mine = [make_msg(1, t) for t in self.want]
        mine[1].content = "stary tekst"
        foreign = make_msg(99, "cudza wiadomość")
        self.chan.history = history_of([foreign] + list(reversed(mine)))
        res = await self.svc.ensure_requirements(self.chan, MagicMock(id=1))
        self.assertIn("zaktualizowane (1", res)
        mine[1].edit.assert_awaited_once()
        foreign.delete.assert_not_awaited()
        self.chan.send.assert_not_awaited()

    async def test_rebuilds_when_layout_differs(self):
        old = [make_msg(1, "stara jedyna wiadomość")]
        self.chan.history = history_of(old)
        await self.svc.ensure_requirements(self.chan, MagicMock(id=1))
        old[0].delete.assert_awaited_once()
        self.assertEqual(self.chan.send.await_count, len(self.want))


class PanelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.guild = MagicMock(spec=discord.Guild)
        self.guild.roles = []
        self.guild.text_channels = []
        self.chan = make_channel("create-partnership")
        self.chan.guild = self.guild
        self.chan.send = AsyncMock()
        self.svc = P.PartnershipService(MagicMock(), Cfg(), lambda m: None)

    async def test_publishes_then_is_idempotent_then_edits_on_change(self):
        me = MagicMock(id=1)
        self.chan.history = history_of([])
        self.assertIn("opublikowany", await self.svc.ensure_panel(self.chan, me))
        sent = self.chan.send.await_args.kwargs
        self.assertIsInstance(sent["view"], P.PanelView)

        msg = make_msg(1, "")
        msg.embeds = [sent["embed"]]
        self.chan.history = history_of([msg])
        self.assertEqual(await self.svc.ensure_panel(self.chan, me), "panel partnerstw aktualny")
        msg.edit.assert_not_awaited()

        old = P.panel_embed("<#999>")                                 # inna treść => inny skrót
        msg.embeds = [old]
        self.assertIn("zaktualizowany", await self.svc.ensure_panel(self.chan, me))
        msg.edit.assert_awaited_once()

    async def test_removes_duplicate_panels(self):
        me = MagicMock(id=1)
        e = P.panel_embed(None)
        m1, m2 = make_msg(1, ""), make_msg(1, "")
        m1.embeds, m2.embeds = [e], [e]
        self.chan.history = history_of([m1, m2])
        await self.svc.ensure_panel(self.chan, me)
        m2.delete.assert_awaited_once()
        m1.delete.assert_not_awaited()

    async def test_views_are_persistent(self):
        for v in (P.PanelView(self.svc), P.TicketView(self.svc)):
            self.assertTrue(v.is_persistent())

    async def test_modal_fits_discord_limits(self):
        m = P.PartnershipModal(self.svc)
        self.assertEqual(len(m.children), 5)
        for c in m.children:
            self.assertLessEqual(len(c.label), 45)
            self.assertLessEqual(len(c.placeholder or ""), 100)


def fake_member(uid=7, name="alex", staff=False, roles=()):
    u = MagicMock(spec=discord.Member)
    u.id, u.name, u.mention = uid, name, f"<@{uid}>"
    u.guild_permissions = MagicMock(administrator=False, manage_channels=staff)
    u.roles = list(roles)
    u.__str__ = lambda self: name
    return u


def fake_interaction(guild, user, channel=None):
    i = MagicMock(spec=discord.Interaction)
    i.guild, i.user, i.channel = guild, user, channel
    i.response = MagicMock()
    i.response.send_message = AsyncMock()
    i.response.send_modal = AsyncMock()
    i.response.defer = AsyncMock()
    i.response.edit_message = AsyncMock()
    i.response.is_done.return_value = False
    i.followup = MagicMock()
    i.followup.send = AsyncMock()
    return i


class TicketTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.logs = []
        self.role = make_role("Partnerships Manager", 555)
        cat = make_category("place for partnerships")
        self.guild = MagicMock(spec=discord.Guild)
        self.guild.name = "HackerOS"
        self.guild.default_role = MagicMock(spec=discord.Role)
        self.guild.me = MagicMock(spec=discord.Member)
        self.guild.roles = [self.role]
        self.guild.categories = [cat]
        self.guild.text_channels = []
        self.cat = cat
        self.ticket = make_channel("ticket-alex")
        self.ticket.send = AsyncMock()
        self.guild.create_text_channel = AsyncMock(return_value=self.ticket)
        client = MagicMock()
        inv = MagicMock()
        inv.guild.name = "Linux PL"
        inv.approximate_member_count = 150
        inv.expires_at = None
        client.fetch_invite = AsyncMock(return_value=inv)
        self.svc = P.PartnershipService(client, Cfg(), self.logs.append)
        self.answers = {"server": "Linux PL", "invite": "https://discord.gg/abc", "members": "150",
                        "topic": "Linux", "pitch": "Tak"}

    async def test_button_opens_modal_or_points_to_existing_ticket(self):
        user = fake_member()
        i = fake_interaction(self.guild, user)
        await self.svc.on_open_clicked(i)
        i.response.send_modal.assert_awaited_once()

        existing = make_channel("ticket-alex", topic=f"{P.TOPIC_PREFIX} | owner:{user.id}")
        self.guild.text_channels = [existing]
        i2 = fake_interaction(self.guild, user)
        await self.svc.on_open_clicked(i2)
        i2.response.send_modal.assert_not_awaited()
        self.assertIn(existing.mention, i2.response.send_message.await_args.args[0])

    async def test_create_ticket_builds_private_channel_and_logs(self):
        user = fake_member()
        i = fake_interaction(self.guild, user)
        await self.svc.create_ticket(i, self.answers)
        kw = self.guild.create_text_channel.await_args.kwargs
        ow = kw["overwrites"]
        self.assertFalse(ow[self.guild.default_role].view_channel)           # prywatny
        self.assertTrue(ow[user].view_channel and ow[user].send_messages)    # autor
        self.assertTrue(ow[self.role].view_channel)                          # Partnerships Manager
        self.assertTrue(ow[self.guild.me].manage_channels)
        self.assertIs(kw["category"], self.cat)
        self.assertEqual(kw["topic"], f"{P.TOPIC_PREFIX} | owner:{user.id}")
        sent = self.ticket.send.await_args.kwargs
        self.assertEqual(len(sent["embeds"]), 2)
        self.assertIn(user.mention, sent["content"])
        self.assertIn(self.role.mention, sent["content"])
        answers_embed = sent["embeds"][1]
        self.assertIn("Zaproszenie działa", answers_embed.fields[-1].value)
        self.assertTrue(any("ticket partnerstwa otwarty" in m for m in self.logs))
        i.followup.send.assert_awaited()

    async def test_below_minimum_members_flagged_not_rejected(self):
        i = fake_interaction(self.guild, fake_member())
        await self.svc.create_ticket(i, {**self.answers, "members": "5"})
        emb = self.ticket.send.await_args.kwargs["embeds"][1]
        members = [f for f in emb.fields if f.name.startswith("Liczba")][0].value
        self.assertIn("poniżej minimum", members)
        self.guild.create_text_channel.assert_awaited_once()                 # decyzja należy do administracji

    async def test_bad_invite_does_not_break_ticket(self):
        self.svc.client.fetch_invite = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "x"))
        i = fake_interaction(self.guild, fake_member())
        await self.svc.create_ticket(i, self.answers)
        emb = self.ticket.send.await_args.kwargs["embeds"][1]
        self.assertIn("Nie udało się zweryfikować", emb.fields[-1].value)

    async def test_missing_category_is_reported(self):
        self.guild.categories = []
        i = fake_interaction(self.guild, fake_member())
        await self.svc.create_ticket(i, self.answers)
        self.guild.create_text_channel.assert_not_awaited()
        self.assertTrue(any("brak kategorii" in m for m in self.logs))
        i.followup.send.assert_awaited()

    async def test_forbidden_is_reported_and_logged(self):
        self.guild.create_text_channel = AsyncMock(side_effect=discord.Forbidden(MagicMock(status=403), "no"))
        i = fake_interaction(self.guild, fake_member())
        await self.svc.create_ticket(i, self.answers)
        self.assertTrue(any("brak uprawnień" in m for m in self.logs))

    async def test_close_permissions(self):
        owner = fake_member(7)
        ch = make_channel("ticket-alex", topic=f"{P.TOPIC_PREFIX} | owner:7")
        # obcy użytkownik
        i = fake_interaction(self.guild, fake_member(8, "eve"), ch)
        await self.svc.on_close_clicked(i)
        self.assertTrue(i.response.send_message.await_args.kwargs["ephemeral"])
        self.assertNotIn("view", i.response.send_message.await_args.kwargs)
        # właściciel
        i = fake_interaction(self.guild, owner, ch)
        await self.svc.on_close_clicked(i)
        self.assertIsInstance(i.response.send_message.await_args.kwargs["view"], P.ConfirmCloseView)
        # manager (rola)
        mgr = fake_member(9, "mgr", roles=[self.role])
        i = fake_interaction(self.guild, mgr, ch)
        await self.svc.on_close_clicked(i)
        self.assertIsInstance(i.response.send_message.await_args.kwargs["view"], P.ConfirmCloseView)
        # nie-ticket
        i = fake_interaction(self.guild, owner, make_channel("general"))
        await self.svc.on_close_clicked(i)
        self.assertIn("nie jest ticket", i.response.send_message.await_args.args[0])

    async def test_close_deletes_channel_and_logs(self):
        ch = make_channel("ticket-alex", topic=f"{P.TOPIC_PREFIX} | owner:7")
        ch.send, ch.delete = AsyncMock(), AsyncMock()
        i = fake_interaction(self.guild, fake_member(7), ch)
        real_sleep = asyncio.sleep
        asyncio.sleep = AsyncMock()
        try:
            await self.svc.close_ticket(i)
        finally:
            asyncio.sleep = real_sleep
        ch.delete.assert_awaited_once()
        self.assertTrue(any("ticket zamknięty" in m for m in self.logs))

    async def test_claim_only_for_staff(self):
        ch = make_channel("ticket-alex", topic=f"{P.TOPIC_PREFIX} | owner:7")
        i = fake_interaction(self.guild, fake_member(7), ch)
        await self.svc.on_claim(i)
        self.assertTrue(i.response.send_message.await_args.kwargs["ephemeral"])
        i = fake_interaction(self.guild, fake_member(9, "mgr", roles=[self.role]), ch)
        await self.svc.on_claim(i)
        self.assertIn("przejął", i.response.send_message.await_args.args[0])
        self.assertTrue(any("przejęty" in m for m in self.logs))


class LogMirrorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.console = []
        self.m = LogMirror(self.console.append)

    async def test_log_goes_to_console_and_channel_batched(self):
        for i in range(30):
            self.m.log(f"linia {i}")
        self.m.quiet("tylko konsola")
        self.assertEqual(len(self.console), 31)
        ch = MagicMock(spec=discord.TextChannel)
        ch.send = AsyncMock()
        sent = await self.m.flush([ch])
        self.assertEqual(sent, 30)
        self.assertEqual(ch.send.await_count, 1)                    # jedna wiadomość na wsad
        text = ch.send.await_args.args[0]
        self.assertTrue(text.startswith("```\n") and text.endswith("\n```"))
        self.assertNotIn("tylko konsola", text)
        self.assertLessEqual(len(text), 2000)
        self.assertEqual(self.m.pending(), 0)

    async def test_no_channel_keeps_buffer(self):
        self.m.log("x")
        self.assertEqual(await self.m.flush([]), 0)
        self.assertEqual(self.m.pending(), 1)

    async def test_failed_send_requeues(self):
        self.m.log("ważna linia")
        ch = MagicMock(spec=discord.TextChannel)
        ch.name = "manager-logs"
        ch.send = AsyncMock(side_effect=discord.Forbidden(MagicMock(status=403), "no"))
        self.assertEqual(await self.m.flush([ch]), 0)
        self.assertEqual(self.m.pending(), 1)                       # nic nie ginie

    async def test_long_output_splits_under_limit_and_escapes_fences(self):
        for i in range(60):
            self.m.log("```" + "y" * 400)
        ch = MagicMock(spec=discord.TextChannel)
        ch.send = AsyncMock()
        await self.m.flush([ch])
        self.assertGreater(ch.send.await_count, 1)
        for c in ch.send.await_args_list:
            body = c.args[0]
            self.assertLessEqual(len(body), 2000)
            self.assertEqual(body.count("```"), 2)                  # tylko nasze ogrodzenie

    async def test_buffer_is_bounded(self):
        m = LogMirror(lambda s: None, maxlen=10)
        for i in range(25):
            m.log(f"l{i}")
        self.assertEqual(m.pending(), 10)
        ch = MagicMock(spec=discord.TextChannel)
        ch.send = AsyncMock()
        await m.flush([ch])
        self.assertIn("pominięto 15", ch.send.await_args.args[0])

    def test_thread_safe(self):
        def work():
            for i in range(500):
                self.m.log(f"t {i}")
        ts = [threading.Thread(target=work) for _ in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(self.m.pending() + self.m.dropped, 4000)

    async def test_multiline_message_becomes_separate_lines(self):
        self.m.log("a\nb")
        self.assertEqual(self.m.pending(), 2)


if __name__ == "__main__":
    unittest.main()
