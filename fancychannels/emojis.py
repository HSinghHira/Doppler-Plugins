"""The emojis offered on the page, with words to find them by. Any other emoji can be pasted."""

import unicodedata

_GROUPS = {
    "Popular": (
        "📢 📣 📌 📜 📋 📰 🗞️ 👋 💬 🗨️ 💭 ❓ 💡 🎫 🛠️ 🤖 🎉 🎁 🎮 🎵 🔊 🎨 📷 🔗 🔒 ⭐ ✨ 🔥 "
        "✅ 🏆 📊 🚨"
    ),
    "Messages and office": (
        "📝 ✏️ 🖊️ 📖 📚 📓 🗂️ 📁 📂 🗃️ 📎 📍 🏷️ 🔖 📅 ⏰ ⏳ 📨 📩 📬 ✉️ 📞 ☎️ 📱 💻 🖥️ ⌨️ 🖱️ "
        "💾 📈 📉 💼 🎓 🔍 🔔 🔕 🗳️ 📤 📥 🧾 🧮"
    ),
    "Signs": (
        "❗ ‼️ ⁉️ ℹ️ ⚠️ ⛔ 🚫 ❌ ☑️ ✔️ ➕ ➖ 💯 🆕 🆓 🆘 🔞 ♻️ ⚙️ 🔧 🔨 🧰 🔑 🔐 🛡️ ⚔️ 🚩 🏁 "
        "🏳️ 🏴 0️⃣ 1️⃣ 2️⃣ 3️⃣ 4️⃣ 5️⃣ 6️⃣ 7️⃣ 8️⃣ 9️⃣ 🔟 ▶️ ⏸️ ⏩ 🔁 🔀 ➡️ ⬇️"
    ),
    "Shapes and hearts": (
        "🔴 🟠 🟡 🟢 🔵 🟣 🟤 ⚫ ⚪ 🟥 🟧 🟨 🟩 🟦 🟪 ⬛ ⬜ 🔶 🔷 🔸 🔹 💠 ❤️ 🧡 💛 💚 💙 💜 "
        "🤎 🖤 🤍 💖 💔 💎 👑 ⚜️ 🌟 💫 ⚡ 💥"
    ),
    "Games and fun": (
        "🕹️ 🎲 🎯 🎳 🃏 🎰 🧩 ♟️ 👾 🎭 🎪 🎬 🎥 📺 🍿 🎤 🎧 🎼 🎹 🎸 🥁 🎻 🎙️ 📻 🖼️ 🖌️ 📸 🪄 "
        "🎈 🎊 🎂 🪅 🏅 🥇 🥈 🥉 ⚽ 🏀 🏈 ⚾ 🎾 🏐 🎱 🏓 🥊 🏋️ 🚴 🏊 🎣 ⛺"
    ),
    "People": (
        "😀 😂 😊 😎 🥳 🤔 😴 😈 💀 👻 👽 🤡 😺 👍 👎 👏 🙌 🙏 🤝 ✌️ 👀 🧠 👤 👥 👨 👩 🧑 👶 "
        "👮 🕵️ 🧑‍💻 🧑‍🎨 🧑‍🏫 🧙 🦸 🥷 🧑‍🚀"
    ),
    "Nature": (
        "🐶 🐱 🐭 🐰 🦊 🐻 🐼 🐯 🦁 🐸 🐵 🐔 🐧 🦉 🦄 🐝 🐛 🦋 🐢 🐍 🐉 🐙 🦈 🐬 🐾 🌸 🌹 🌻 "
        "🌺 🍀 🌿 🌵 🌲 🌴 🍁 🍄 🌍 🌙 ☀️ ⛅ 🌧️ ❄️ 🌈 🌊 ☄️ 🪐"
    ),
    "Food and places": (
        "🍕 🍔 🍟 🌮 🍣 🍜 🍰 🍩 🍪 🍫 🍎 🍓 🍉 🍇 🥑 ☕ 🍵 🍺 🍷 🥤 🏠 🏢 🏫 🏥 🏦 🏪 🏰 🗼 "
        "🗽 🌆 🌃 🏖️ 🏔️ 🏝️ 🚗 🚀 ✈️ 🚢 🚂 🛸 🗺️ 🧭 🧳 🛒 🛍️ 💰 💵 💳 🪙"
    ),
}
# Discord people look for channels, and Unicode calls these something else.
_WORDS = {
    "📢": "announcements news", "📣": "announcements news", "📌": "important info", "📜": "rules log",
    "📋": "rules list", "📰": "news updates", "👋": "welcome hello", "💬": "chat general talk",
    "🗨️": "chat general", "💭": "off topic", "❓": "help support faq", "💡": "suggestions ideas",
    "🎫": "tickets support", "🛠️": "support staff", "🤖": "bot commands", "🎉": "giveaway events party",
    "🎁": "giveaway", "🎮": "gaming games", "🎵": "music", "🔊": "voice", "🎨": "art roles", "📷": "photos media",
    "🔗": "links", "🔒": "private staff", "⭐": "starboard", "✅": "verify", "🏆": "leaderboard levels",
    "📊": "polls stats", "🚨": "reports alerts", "🛡️": "moderation staff", "📝": "apply notes log",
    "📅": "events calendar", "📸": "photos selfies media", "🗳️": "vote polls", "🎥": "stream video",
    "📺": "stream clips", "😂": "memes funny", "🔔": "notifications", "💻": "coding tech",
    "🧑‍💻": "coding developer", "🎙️": "podcast voice", "🛒": "shop market", "👑": "owner vip",
    "💎": "boosters vip", "ℹ️": "info information", "🔞": "adults", "🐛": "bugs",
}


def _name(emoji: str) -> str:
    names = (unicodedata.name(character, "") for character in emoji if character not in "\ufe0f\u200d\u20e3")
    return " ".join(name.lower() for name in names if name)


def groups() -> list[dict]:
    return [
        {"name": name, "emojis": [
            {"emoji": emoji, "name": _name(emoji), "words": _WORDS.get(emoji, "")} for emoji in emojis.split()
        ]}
        for name, emojis in _GROUPS.items()
    ]
