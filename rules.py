from __future__ import annotations

import discord

from dc_common import find_channel, split_sections, sync_messages

REQ_PLACEHOLDER = "{partnership_requirements}"
SITE_PLACEHOLDER = "{site_url}"

RULES_TEXT = """\
# ⚡ HackerOS Discord Server Rules ⚡

👋 Welcome to the HackerOS server! Please read the rules carefully before you start chatting.

🔗 **HackerOS website:** 🌐 <{site_url}/Home-page.html>

## 🔥 1. General Provisions
📌 By joining the server, you accept these rules.
📌 The server is about the HackerOS system, gaming, cybersecurity and open source.
📌 The administration reserves the right to change the rules at any time.
📌 Follow the [Discord Terms of Service](https://discord.com/terms), the [Community Guidelines](https://discord.com/guidelines) and Polish law.

## 🚀 2. Rules of Conduct
✅ Be polite and respectful to others.
✅ No spam, flooding, NSFW content or piracy.
✅ Discussions about hacking must stay ethical and educational.
✅ Do not share other people's personal data.

## 📢 3. Channels and Communication
💬 Use each channel for its intended purpose.
📌 Do not advertise servers, projects or products without the administration's consent. Interested in a partnership? See {partnership_requirements}.
🔎 Before asking a question, check the documentation and the existing channels.

## 🛡️ 4. Cybersecurity
⚡ Illegal hacking is not tolerated on this server.
🛠️ Hacking tools may be discussed only in an ethical, legal and educational context.
🚨 Do not share working exploits, malware or instructions for attacking systems you do not own or have no permission to test.
🔒 Do not promote data theft, phishing, scams or malware.

## ⚖️ 5. Sanctions
🚫 Violating the rules may result in:
🔹 Warning
🔹 Mute
🔹 Kick
🔹 Ban
⚠️ Serious violations may be punished immediately, without prior warning.
🛑 Administration decisions are final.

## 🎯 6. Final Provisions
🔄 The administration reserves the right to interpret these rules.
🤝 Thanks for following the rules and have fun! 🚀
"""


def render_rules(site_url: str, req_channel: discord.abc.GuildChannel | None = None) -> list[str]:
    """Regulamin podzielony na wiadomości <= 2000 znaków (cięcie na nagłówkach sekcji)."""
    req = req_channel.mention if req_channel is not None else "`#partnership-requirements`"
    text = RULES_TEXT.replace(SITE_PLACEHOLDER, site_url.rstrip("/")).replace(REQ_PLACEHOLDER, req)
    return split_sections(text)


async def ensure_rules(channel: discord.TextChannel, me: discord.abc.Snowflake, dcfg, log=print) -> str:
    req = find_channel(channel.guild, dcfg.partner_category, dcfg.partner_req_channel,
                       dcfg.partner_req_channel_id, log)
    return "regulamin " + await sync_messages(channel, me, render_rules(dcfg.site_url, req), log)
