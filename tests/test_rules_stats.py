import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import discord  # noqa: E402

import discord_bot as B  # noqa: E402
import rules as R  # noqa: E402
import stats as S  # noqa: E402
from test_partnerships import history_of, make_category, make_channel, make_msg  # noqa: E402

SITE = "https://hackeros-linux-system.github.io/HackerOS-Website"


class Cfg:
    site_url = SITE
    lang = "pl"
    info_category = "information"
    partner_category = "place for partnerships"
    partner_req_channel = "partnership-requirements"
    partner_req_channel_id = 0


class RulesTests(unittest.IsolatedAsyncioTestCase):
    def test_rules_fit_limit_and_contain_every_section(self):
        parts = R.render_rules(SITE)
        self.assertTrue(all(0 < len(p) <= 2000 for p in parts), [len(p) for p in parts])
        text = "\n".join(parts)
        for needle in ("⚡ HackerOS Discord Server Rules ⚡", "1. General Provisions", "2. Rules of Conduct",
                       "3. Channels and Communication", "4. Cybersecurity", "5. Sanctions", "6. Final Provisions",
                       "🔹 Warning", "🔹 Mute", "🔹 Kick", "🔹 Ban", "Administration decisions are final",
                       f"<{SITE}/Home-page.html>", "Thanks for following the rules and have fun! 🚀"):
            self.assertIn(needle, text)
        self.assertNotIn("{", text)                                   # żadnych niepodmienionych placeholderów
        self.assertTrue(parts[0].startswith("# ⚡"))
        for p in parts:
            self.assertRegex(p, r"^#{1,2} ")

    def test_site_url_trailing_slash_and_channel_mention(self):
        ch = make_channel("partnership-requirements")
        text = "\n".join(R.render_rules(SITE + "/", ch))
        self.assertIn(f"<{SITE}/Home-page.html>", text)
        self.assertIn(ch.mention, text)
        self.assertIn("`#partnership-requirements`", "\n".join(R.render_rules(SITE)))

    async def test_ensure_rules_publishes_pins_state_and_restores_edits(self):
        cat = make_category("welcome")
        guild = MagicMock(spec=discord.Guild)
        guild.text_channels, guild.categories = [], [cat]
        chan = make_channel("rules", cat)
        chan.guild, chan.send = guild, AsyncMock()
        chan.history = history_of([])
        me = MagicMock(id=1)
        self.assertIn("opublikowane", await R.ensure_rules(chan, me, Cfg()))
        want = [c.kwargs["content"] for c in chan.send.await_args_list]
        self.assertEqual(want, R.render_rules(SITE))

        mine = [make_msg(1, t) for t in want]
        chan.history = history_of(list(reversed(mine)))
        self.assertEqual(await R.ensure_rules(chan, me, Cfg()), "regulamin aktualne")

        mine[0].content = "ktoś podmienił / zmieniono treść"
        self.assertIn("zaktualizowane (1", await R.ensure_rules(chan, me, Cfg()))
        mine[0].edit.assert_awaited_once()


def guild_with_category(cat, voice=()):
    g = MagicMock(spec=discord.Guild)
    g.name = "HackerOS"
    g.default_role = MagicMock(spec=discord.Role)
    g.me = MagicMock(spec=discord.Member)
    g.categories = [cat]
    g.create_voice_channel = AsyncMock()
    cat.voice_channels = list(voice)
    return g


def voice(name):
    v = MagicMock(spec=discord.VoiceChannel)
    v.name = name
    v.edit = AsyncMock()
    return v


class StatsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.logs, self.quiet = [], []
        self.svc = S.StatsService(Cfg(), self.logs.append, self.quiet.append)
        self.cat = make_category("📊｜Information")
        perms = MagicMock(view_channel=True, manage_channels=True, connect=True)
        self.cat.permissions_for = lambda me: perms

    def test_names_prefixes_and_limit(self):
        self.assertEqual(S.stat_name("members", "128", "pl"), "👥 Członkowie: 128")
        self.assertEqual(S.stat_name("members", "128", "en"), "👥 Members: 128")
        self.assertLessEqual(len(S.stat_name("release", "x" * 300, "pl")), 100)

    def test_compute_values_skips_unknown(self):
        v = S.compute_values(120, None, 3, None)
        self.assertEqual(v, {"members": "120", "boosts": "3"})
        v = S.compute_values(120, 45, 0, {"release": "v1.2", "editions": 13, "docs": 0})
        self.assertEqual(v, {"members": "120", "online": "45", "boosts": "0", "release": "v1.2", "editions": "13"})

    def test_finds_existing_in_any_language(self):
        a, b = voice("👥 Members: 10"), voice("Voice chat")
        self.cat.voice_channels = [a, b]
        self.assertEqual(S.find_stat_channels(self.cat), {"members": a})

    async def test_creates_missing_locked_voice_channels(self):
        g = guild_with_category(self.cat)
        values = S.compute_values(120, 45, 3, {"release": "v1.2", "editions": 13, "docs": 60})
        created, renamed = await self.svc.update(g, values)
        self.assertEqual((created, renamed), (6, 0))
        first = g.create_voice_channel.await_args_list[0].kwargs
        self.assertEqual(first["name"], "👥 Członkowie: 120")
        self.assertIs(first["category"], self.cat)
        ow = first["overwrites"]
        self.assertFalse(ow[g.default_role].connect)                  # nikt nie dołączy
        self.assertTrue(ow[g.default_role].view_channel)
        self.assertTrue(ow[g.me].manage_channels)

    async def test_renames_only_changed_and_is_idempotent(self):
        same, old = voice("👥 Członkowie: 120"), voice("🟢 Online: 40")
        g = guild_with_category(self.cat, [same, old])
        created, renamed = await self.svc.update(g, {"members": "120", "online": "45"})
        self.assertEqual((created, renamed), (0, 1))
        same.edit.assert_not_awaited()                                # ta sama nazwa = zero wywołań API
        old.edit.assert_awaited_once()
        self.assertEqual(old.edit.await_args.kwargs["name"], "🟢 Online: 45")
        self.assertEqual(self.logs, [])                               # rename nie zaśmieca kanału logów
        self.assertTrue(self.quiet)

    async def test_missing_category_and_permissions_raise(self):
        g = guild_with_category(self.cat)
        g.categories = []
        with self.assertRaises(LookupError):
            await self.svc.update(g, {"members": "1"})
        g.categories = [self.cat]
        self.cat.permissions_for = lambda me: MagicMock(view_channel=True, manage_channels=False, connect=True)
        with self.assertRaises(PermissionError):
            await self.svc.update(g, {"members": "1"})


class FactsTests(unittest.TestCase):
    def test_build_facts(self):
        core = MagicMock()
        core.parse_mkobj.return_value = {"en": {"content": {"editions": {"official": "<p>x</p>", "hydra": "<p>y</p>",
                                                                          "releaseCycleP": "z"}}}}
        facts = B.build_facts(core, "src", {"a": {}, "b": {}}, [("v2", MagicMock()), ("v1", MagicMock())], B.DiscordConfig())
        self.assertEqual(facts, {"docs": 2, "release": "v2", "editions": 2, "edition_names": ["Official", "Hydra"]})

    def test_build_facts_survives_bad_source(self):
        core = MagicMock()
        core.parse_mkobj.side_effect = ValueError("zepsute")
        facts = B.build_facts(core, "src", {}, [], B.DiscordConfig())
        self.assertEqual(facts, {"docs": 0})

    def test_config_defaults_and_minimum_interval(self):
        c = B.DiscordConfig.from_env()
        self.assertEqual((c.rules_channel, c.info_category, c.stats_interval), ("rules", "information", 600))


if __name__ == "__main__":
    unittest.main()
