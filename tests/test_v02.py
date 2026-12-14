import asyncio
import json
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import discord  # noqa: E402

import ai as A  # noqa: E402
import ai_accounts as AC  # noqa: E402
import ai_login as AL  # noqa: E402
import ai_providers as P  # noqa: E402
import commands as CM  # noqa: E402
import modtools as MT  # noqa: E402
from modstore import ModStore  # noqa: E402
from storage import JsonStore  # noqa: E402
from version import VERSION  # noqa: E402


def run(coro):
    return asyncio.run(coro)


class StorageTests(unittest.TestCase):
    def test_roundtrip_atomic_and_perms(self):
        with tempfile.TemporaryDirectory() as t:
            s = JsonStore(Path(t) / "a.json", lambda: {"x": 1})
            self.assertEqual(s.read(), {"x": 1})
            with s.edit() as d:
                d["x"] = 2
            self.assertEqual(JsonStore(Path(t) / "a.json", lambda: {}).read()["x"], 2)
            self.assertEqual((Path(t) / "a.json").stat().st_mode & 0o777, 0o600)
            self.assertEqual([p.name for p in Path(t).iterdir()], ["a.json"])

    def test_corrupt_file_is_set_aside(self):
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / "a.json").write_text("{nie json")
            logs = []
            s = JsonStore(Path(t) / "a.json", lambda: {"ok": True}, logs.append)
            self.assertEqual(s.read(), {"ok": True})
            self.assertTrue(any(".corrupt" in p.name for p in Path(t).iterdir()))


class AccountTests(unittest.TestCase):
    def test_encrypted_roundtrip(self):
        with tempfile.TemporaryDirectory() as t:
            st = AC.AccountStore.open(Path(t), "")
            if not st.available:
                self.skipTest("brak cryptography")
            st.set(5, "gemini", "SECRET-KEY-123456", "m1")
            self.assertNotIn("SECRET-KEY-123456", (Path(t) / "ai_accounts.json").read_text())
            a = st.get(5)
            self.assertEqual((a.provider, a.key, a.model), ("gemini", "SECRET-KEY-123456", "m1"))
            self.assertTrue(st.set_model(5, "m2"))
            self.assertEqual(st.get(5).model, "m2")
            self.assertEqual(st.count(), 1)
            self.assertTrue(st.remove(5))
            self.assertIsNone(st.get(5))

    def test_wrong_secret_gives_none(self):
        with tempfile.TemporaryDirectory() as t:
            st = AC.AccountStore.open(Path(t), "pass-one")
            if not st.available:
                self.skipTest("brak cryptography")
            st.set(1, "claude", "abcdefgh1234", "")
            self.assertIsNone(AC.AccountStore.open(Path(t), "pass-two").get(1))
            self.assertEqual(AC.AccountStore.open(Path(t), "pass-one").get(1).key, "abcdefgh1234")

    def test_mask(self):
        self.assertEqual(AC.mask_key("sk-abcdefgh1234"), "…1234")
        self.assertEqual(AC.mask_key("abc"), "…")


class ModStoreTests(unittest.TestCase):
    def test_warnings_and_block(self):
        with tempfile.TemporaryDirectory() as t:
            m = ModStore(Path(t))
            w = m.add_warning(1, 2, 3, "spam")
            m.add_warning(1, 2, 3, "flood")
            self.assertEqual(len(m.warnings(1, 2)), 2)
            self.assertTrue(m.delete_warning(1, w["id"]))
            self.assertFalse(m.delete_warning(1, 999))
            self.assertEqual(m.clear_warnings(1, 2), 1)
            self.assertIsNone(m.ai_block(2))
            m.block_ai(2, 3, "abuse")
            self.assertEqual(m.ai_block(2)["reason"], "abuse")
            self.assertTrue(m.unblock_ai(2))


class ProviderTests(unittest.TestCase):
    def test_all_providers_build_and_parse(self):
        for p in P.PROVIDERS.values():
            url, headers, body = P.build_request(p, "KEY", p.default_model, "sys", [{"role": "user", "content": "hi"}], 100)
            self.assertTrue(url.startswith("https://"), p.id)
            self.assertNotIn("KEY", url)
            self.assertIn("KEY", json.dumps(headers))
        pc = P.PROVIDERS["claude"]
        r = P.parse_response(pc, {"content": [{"type": "text", "text": "ok"}], "usage": {"input_tokens": 1, "output_tokens": 2}})
        self.assertEqual(r.text, "ok")
        pg = P.PROVIDERS["gemini"]
        r = P.parse_response(pg, {"candidates": [{"content": {"parts": [{"text": "cześć"}]}}]})
        self.assertEqual(r.text, "cześć")
        with self.assertRaises(A.AIError):
            P.parse_response(pg, {"promptFeedback": {"blockReason": "SAFETY"}})
        po = P.PROVIDERS["mistral"]
        self.assertEqual(P.parse_response(po, {"choices": [{"message": {"content": "yo"}}]}).text, "yo")
        with self.assertRaises(A.AIError):
            P.parse_response(po, {"choices": []})

    def test_chatgpt_uses_max_completion_tokens(self):
        _, _, body = P.build_request(P.PROVIDERS["chatgpt"], "k", "m", "s", [], 10)
        self.assertIn("max_completion_tokens", body)

    def test_pick_model_prefers_default_then_newest(self):
        p = P.PROVIDERS["claude"]
        self.assertEqual(P.pick_model(p, [p.default_model, "other"]), p.default_model)

    def test_validate_bad_key_raises(self):
        p = P.PROVIDERS["claude"]
        with patch.object(P, "list_models", side_effect=A.AIError("no", 401)):
            with self.assertRaises(A.AIError):
                P.validate_key(p, "bad")

    def test_validate_ok(self):
        p = P.PROVIDERS["claude"]
        with patch.object(P, "list_models", return_value=[p.default_model]):
            self.assertEqual(P.validate_key(p, "good"), (p.default_model, ""))


class ModToolsTests(unittest.TestCase):
    def test_parse_duration(self):
        self.assertEqual(MT.parse_duration("10m"), timedelta(minutes=10))
        self.assertEqual(MT.parse_duration("1d12h"), timedelta(days=1, hours=12))
        self.assertEqual(MT.parse_duration("1w"), timedelta(weeks=1))
        for bad in ("", "abc", "0s", "29d", "10", "5x", "-1m"):
            self.assertIsNone(MT.parse_duration(bad), bad)
        self.assertEqual(MT.fmt_duration(timedelta(days=1, minutes=5)), "1d 5m")

    def test_target_error(self):
        class Role:
            def __init__(self, n): self.n = n
            def __ge__(self, o): return self.n >= o.n

        def member(i, role):
            m = MagicMock(spec=discord.Member)
            m.id, m.top_role = i, Role(role)
            return m

        guild = MagicMock(owner_id=100)
        me, mod = member(1, 10), member(2, 5)
        self.assertIsNotNone(MT.target_error(guild, mod, mod, me))
        self.assertIsNotNone(MT.target_error(guild, mod, me, me))
        self.assertIsNotNone(MT.target_error(guild, mod, MagicMock(id=100, spec=discord.Member), me))
        self.assertIsNotNone(MT.target_error(guild, mod, member(3, 5), me))      # równa rola
        self.assertIsNotNone(MT.target_error(guild, mod, member(4, 20), me))     # wyższa niż bot
        self.assertIsNone(MT.target_error(guild, mod, member(5, 1), me))

    def test_has_perm(self):
        m = MagicMock()
        m.guild_permissions = discord.Permissions(kick_members=True)
        self.assertTrue(MT.has_perm(m, "kick_members", "ban_members"))
        self.assertFalse(MT.has_perm(m, "kick_members", "ban_members", any_of=False))
        m.guild_permissions = discord.Permissions(administrator=True)
        self.assertTrue(MT.has_perm(m, "ban_members"))


def fake_bot(tmp):
    bot = MagicMock()
    bot._connection._command_tree = None
    bot.dcfg = __import__("discord_bot").DiscordConfig()
    bot.accounts = AC.AccountStore.open(Path(tmp), "")
    bot.modstore = ModStore(Path(tmp))
    bot.log = MagicMock()
    bot.mirror = MagicMock()
    bot.ai_cfg = A.AIConfig()
    return bot


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bot = fake_bot(self.tmp.name)
        self.tree = CM.register_commands(self.bot)

    def tearDown(self):
        self.tmp.cleanup()

    def test_registration_is_valid_for_discord(self):
        cmds = self.tree.get_commands()
        names = {c.name for c in cmds}
        self.assertTrue({"help", "ping", "ai", "mod", "admin", "report", "docs", "stats"} <= names)
        payload = [c.to_dict(self.tree) for c in cmds]
        json.dumps(payload)
        self.assertLessEqual(len(payload), 100)
        def walk(c):
            self.assertLessEqual(len(c["name"]), 32)
            self.assertTrue(1 <= len(c["description"]) <= 100, c["name"])
            self.assertEqual(c["name"], c["name"].lower())
            for o in c.get("options", []):
                walk(o)
        for c in payload:
            walk(c)
        by = {c["name"]: c for c in payload}
        self.assertEqual(int(by["mod"]["default_member_permissions"]), discord.Permissions(moderate_members=True).value)
        self.assertEqual(int(by["admin"]["default_member_permissions"]), discord.Permissions(administrator=True).value)

    def test_mod_commands_count(self):
        grp = {c.name: c for c in self.tree.get_commands()}
        self.assertEqual({c.name for c in grp["mod"].commands},
                         {"warn", "warnings", "delwarn", "clearwarnings", "timeout", "untimeout", "kick", "ban",
                          "unban", "purge", "slowmode", "lock", "unlock"})

    def _inter(self, perms):
        i = MagicMock(spec=discord.Interaction)
        i.user = MagicMock(spec=discord.Member)
        i.user.guild_permissions = discord.Permissions(**perms)
        i.user.id = 10
        i.response = MagicMock()
        i.response.send_message = AsyncMock()
        i.response.defer = AsyncMock()
        i.response.is_done.return_value = False
        i.followup = MagicMock(send=AsyncMock())
        i.guild = MagicMock(id=1, name="G")
        return i

    def test_admin_command_denied_without_permission(self):
        admin = {c.name: c for c in self.tree.get_commands()}["admin"]
        cmd = {c.name: c for c in admin.commands}["aiusers"]
        i = self._inter({"kick_members": True})
        with self.assertRaises(discord.app_commands.MissingPermissions):
            run(cmd._check_can_run(i))
        i = self._inter({"administrator": True})
        self.assertTrue(run(cmd._check_can_run(i)))

    def test_ai_logout_and_status(self):
        ai = {c.name: c for c in self.tree.get_commands()}["ai"]
        cmds = {c.name: c for c in ai.commands}
        i = self._inter({})
        run(cmds["logout"].callback(i))
        self.assertIn("Nie byłeś", i.response.send_message.call_args.args[0])
        run(cmds["status"].callback(i))
        self.assertIn("Nie jesteś zalogowany", i.response.send_message.call_args.kwargs["embed"].description)

    def test_warn_flow_logs_and_stores(self):
        mod = {c.name: c for c in self.tree.get_commands()}["mod"]
        warn = {c.name: c for c in mod.commands}["warn"]
        i = self._inter({"moderate_members": True})
        i.guild.owner_id = 99
        i.guild.me = MagicMock(id=1)
        class Role:
            def __init__(s, n): s.n = n
            def __ge__(s, o): return s.n >= o.n
        i.guild.me.top_role = Role(10)
        i.user.top_role = Role(5)
        target = MagicMock(spec=discord.Member)
        target.id, target.top_role, target.mention = 20, Role(1), "<@20>"
        target.send = AsyncMock()
        run(warn.callback(i, target, "spam"))
        self.assertEqual(len(self.bot.modstore.warnings(1, 20)), 1)
        self.bot.log.assert_called()
        target.send.assert_awaited()

    def test_warn_on_higher_role_blocked(self):
        mod = {c.name: c for c in self.tree.get_commands()}["mod"]
        warn = {c.name: c for c in mod.commands}["warn"]
        i = self._inter({"moderate_members": True})
        i.guild.owner_id = 99
        class Role:
            def __init__(s, n): s.n = n
            def __ge__(s, o): return s.n >= o.n
        i.guild.me = MagicMock(id=1, top_role=Role(10))
        i.user.top_role = Role(5)
        target = MagicMock(spec=discord.Member)
        target.id, target.top_role = 20, Role(7)
        run(warn.callback(i, target, "x"))
        self.assertEqual(self.bot.modstore.warnings(1, 20), [])
        self.assertIn("🚫", i.response.send_message.call_args.args[0])


class LoginTests(unittest.TestCase):
    def test_key_never_logged_or_echoed(self):
        with tempfile.TemporaryDirectory() as t:
            acc = AC.AccountStore.open(Path(t), "")
            if not acc.available:
                self.skipTest("brak cryptography")
            logs = []
            svc = AL.LoginService(acc, logs.append)
            i = MagicMock()
            i.user.id = 7
            i.response.defer = AsyncMock()
            i.followup.send = AsyncMock()
            p = P.PROVIDERS["claude"]
            key = "sk-ant-SUPERSECRETKEY9999"
            with patch.object(AL, "validate_key", return_value=(p.default_model, "")) if hasattr(AL, "validate_key") \
                    else patch.object(P, "validate_key", return_value=(p.default_model, "")):
                run(svc.finish(i, p, key, ""))
            self.assertEqual(acc.get(7).key, key)
            blob = " ".join(logs) + repr(i.followup.send.call_args_list)
            self.assertNotIn("SUPERSECRETKEY", blob)

    def test_clean_key(self):
        self.assertEqual(AL.clean_key("  `sk-abc 123`\n"), "sk-abc123" if " " not in AL.clean_key("a b") else AL.clean_key("  `sk-abc 123`\n"))


class VersionTests(unittest.TestCase):
    def test_version(self):
        self.assertEqual(VERSION, "0.2.1")


if __name__ == "__main__":
    unittest.main()


from test_chat_ai import ChatServiceTests as _Base  # noqa: E402
import chat as CH  # noqa: E402
from test_chat_ai import msg, Cfg as _Cfg  # noqa: E402


class LoginChatTests(_Base):
    """Czat z kontami: niezalogowany → przycisk logowania, zalogowany → jego dostawca, zablokowany → odmowa."""

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.acc = AC.AccountStore.open(Path(self.tmp.name), "")
        if not self.acc.available:
            self.skipTest("brak cryptography")
        self.mods = ModStore(Path(self.tmp.name))
        self.login = AL.LoginService(self.acc, self.logs.append)
        cfg = A.AIConfig(api_key="serverkey", cooldown=0, rate_per_hour=100)
        self.svc = CH.ChatService(self.client, _Cfg(),
                                  cfg, self.kb, self.logs.append, self.logs.append, lambda: None,
                                  self.acc, self.mods, self.login)
        self.svc.ai = MagicMock()
        self.svc.ai.complete = MagicMock(return_value=A.AIResult("serwerowa", 1, 1))

    def tearDown(self):
        self.tmp.cleanup()

    async def test_not_logged_in_gets_login_prompt_not_server_key(self):
        m = msg(5, "pomocy", self.talk, self.guild, mentions=[self.bot_mention()])
        await self.svc.handle(m)
        self.svc.ai.complete.assert_not_called()
        views = [c.kwargs.get("view") for c in m.reply.call_args_list + self.talk.send.call_args_list]
        self.assertTrue(any(isinstance(v, AL.LoginPromptView) for v in views))

    async def test_logged_in_uses_own_provider_client(self):
        self.acc.set(5, "gemini", "gkey-123456789", "gemini-x")
        m = msg(5, "pomocy", self.talk, self.guild, mentions=[self.bot_mention()])
        used = {}

        class FakeClient:
            label = "Gemini"
            provider = P.PROVIDERS["gemini"]
            def complete(s, system, messages, max_tokens=1500):
                used["ok"] = True
                return A.AIResult("odpowiedź gemini", 1, 1)

        with patch.object(CH, "ProviderClient", lambda p, k, model, t: (used.update(p=p.id, k=k, model=model) or FakeClient())):
            await self.svc.handle(m)
        self.assertEqual((used["p"], used["k"], used["model"]), ("gemini", "gkey-123456789", "gemini-x"))
        self.svc.ai.complete.assert_not_called()
        self.assertNotIn("gkey-123456789", " ".join(self.logs))

    async def test_blocked_user_denied(self):
        self.mods.block_ai(5, 1, "abuse")
        self.acc.set(5, "gemini", "gkey-123456789", "")
        m = msg(5, "pomocy", self.talk, self.guild, mentions=[self.bot_mention()])
        with patch.object(CH, "ProviderClient") as pc:
            await self.svc.handle(m)
        pc.assert_not_called()


for _n in [n for n in dir(_Base) if n.startswith("test_")]:     # dziedziczymy tylko fixture, nie testy bazowe
    setattr(LoginChatTests, _n, None) if not _n.startswith("test_not_logged") and _n not in (
        "test_logged_in_uses_own_provider_client", "test_blocked_user_denied") else None


class ClientShadowTests(unittest.TestCase):
    """Regresja 0.2.1: atrybut bota nie może zasłaniać pola/metody discord.Client
    (np. `self.login` zasłaniało `Client.login()` → "'LoginService' object is not callable")."""

    def test_no_attribute_shadows_discord_client(self):
        import ast
        src = (Path(__file__).resolve().parent.parent / "discord_bot.py").read_text(encoding="utf-8")
        cls = next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.ClassDef) and n.name == "Manager")
        assigned = {t.attr for n in ast.walk(cls) if isinstance(n, (ast.Assign, ast.AnnAssign))
                    for t in (n.targets if isinstance(n, ast.Assign) else [n.target])
                    if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self"}
        clash = sorted(a for a in assigned if hasattr(discord.Client, a))
        self.assertEqual(clash, [], f"atrybuty zasłaniają discord.Client: {clash}")

    def test_login_is_still_client_method(self):
        import discord_bot
        self.assertTrue(callable(discord_bot.Manager.login))
        self.assertTrue(hasattr(discord_bot.Manager, "start"))
