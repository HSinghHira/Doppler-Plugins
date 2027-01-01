"""Ready-made rules, and examples that put some of them together."""

from .rules import CARDS, CLASSIC, HEADLINES, QUOTES, Rule, RuleSet

# id: (group, emoji, name, text)
_RULES = {
    "respect": ("Getting along", "🤝", "Be respectful",
                "Treat everyone the way you want to be treated. Insults, harassment and personal attacks are not "
                "welcome here."),
    "hate": ("Getting along", "🚫", "No hate speech",
             "Racism, sexism, homophobia, transphobia and any other kind of discrimination lead to a ban."),
    "drama": ("Getting along", "🕊️", "Leave arguments outside",
              "Do not bring fights from elsewhere into this server. Settle them in private messages, or ask the staff "
              "for help."),
    "topics": ("Getting along", "🗳️", "Avoid heated topics",
               "Politics and religion tend to end in arguments. Please discuss them somewhere else."),
    "names": ("Getting along", "🏷️", "Use a suitable name and picture",
              "Your name, picture and status must not be offensive, sexual or made to look like somebody else."),
    "spam": ("Chatting", "📵", "No spam",
             "Do not flood the chat with repeated messages, emojis, capital letters or needless mentions."),
    "channels": ("Chatting", "🧭", "Use the right channel",
                 "Read the channel's description before you post, and keep conversations on topic."),
    "language": ("Chatting", "💬", "Write in English",
                 "Please use English in the public channels, so that everyone can follow along."),
    "mentions": ("Chatting", "🔔", "Do not ping without a reason",
                 "Only mention people and roles when it matters. The staff read the chat anyway."),
    "advertising": ("Chatting", "📣", "No advertising",
                    "Do not promote servers, channels, shops or social media without permission, also not in private "
                    "messages to members."),
    "spoilers": ("Chatting", "🤫", "Hide spoilers",
                 "Put spoilers for games, films and series between two bars, like ||this||, and say what they are "
                 "about."),
    "nsfw": ("Staying safe", "🔞", "Keep it suitable for everyone",
             "No sexual, violent or shocking messages, pictures, links or emojis."),
    "privacy": ("Staying safe", "🔒", "Protect privacy",
                "Never share personal details of others, such as names, photos, addresses or private messages. Be "
                "careful with your own, too."),
    "scams": ("Staying safe", "🎣", "No scams or harmful links",
              "Links to scams, malware, fake giveaways or cracked software lead to a ban."),
    "illegal": ("Staying safe", "⚖️", "Nothing illegal",
                "Do not share or ask for anything that is against the law, such as pirated games or films."),
    "tos": ("Staying safe", "📘", "Follow Discord's rules",
            "Discord's [Terms of Service](https://discord.com/terms) and "
            "[Community Guidelines](https://discord.com/guidelines) apply here, too. You must be at least 13 years "
            "old, or older where your country requires it."),
    "cheating": ("Gaming", "🎮", "No cheating",
                 "Do not use, share or ask for cheats, hacks or exploits, and do not trade or sell accounts."),
    "sportsmanship": ("Gaming", "🏆", "Be a good sport",
                      "Win and lose with good grace. Help new players instead of making fun of them."),
    "voice": ("Voice", "🎙️", "Be considerate in voice channels",
              "Use push to talk if it is loud around you. No screaming, soundboard spam or music through your "
              "microphone."),
    "recording": ("Voice", "⏺️", "Ask before you record",
                  "Do not record or stream a voice channel unless everyone in it agrees."),
    "homework": ("Learning", "🧠", "Help, do not hand over answers",
                 "Explain how to get to the solution. Do not ask others to do your homework or exams for you."),
    "questions": ("Learning", "❓", "Ask good questions",
                  "Say what you want to do, what you have tried and where you are stuck. There are no stupid "
                  "questions."),
    "credit": ("Creating", "🎨", "Give credit",
               "Only share work as your own if it is. Name the artist when you post somebody else's."),
    "criticism": ("Creating", "✍️", "Be kind when you criticise",
                  "Say what works and what could be better. Only give criticism when somebody asks for it."),
    "staff": ("Staff", "🛡️", "Listen to the staff",
              "The staff have the last word. If you disagree with a decision, talk to them in private and not in the "
              "chat."),
    "report": ("Staff", "🚨", "Report problems",
               "Tell the staff when somebody breaks the rules, instead of handling it yourself."),
    "alts": ("Staff", "👥", "One account only",
             "Do not use a second account to get around a mute or a ban."),
    "sense": ("Staff", "💡", "Use common sense",
              "Not everything can be listed here. The staff may act on anything that harms the community."),
}

_EXAMPLES = (
    ("community", "🌍 Community", "Server Rules", CLASSIC, "number", 0x5865F2,
     "Welcome! These rules keep this a friendly place for everyone.",
     ("respect", "hate", "spam", "channels", "nsfw", "advertising", "privacy", "staff", "tos")),
    ("gaming", "🎮 Gaming", "Game On, Play Fair", HEADLINES, "icon", 0x57F287,
     "Read these before you jump into a match.",
     ("respect", "cheating", "sportsmanship", "voice", "spoilers", "advertising", "staff")),
    ("friends", "🛋️ Friends", "House Rules", CLASSIC, "icon", 0xFEE75C,
     "Few rules, good times.", ("respect", "nsfw", "drama", "sense")),
    ("learning", "📚 Learning", "Study Hall Rules", QUOTES, "paragraph", 0x3498DB,
     "So that everyone can learn in peace.",
     ("respect", "questions", "homework", "channels", "spam", "illegal", "staff")),
    ("creators", "🎨 Creators", "Studio Rules", CARDS, "icon", 0xEB459E,
     "A place to show what you make.", ("respect", "credit", "criticism", "advertising", "nsfw", "staff")),
    ("voice", "🎙️ Voice channels", "Voice Rules", QUOTES, "keycap", 0x9B59B6,
     "", ("respect", "voice", "recording", "staff")),
    ("empty", "📄 Empty", "", CLASSIC, "number", 0x5865F2, "", ()),
)


def ready_made() -> list[dict]:
    return [
        {"id": key, "group": group, "emoji": emoji, "title": title, "text": text}
        for key, (group, emoji, title, text) in _RULES.items()
    ]


def examples() -> dict[str, tuple[str, RuleSet]]:
    """A name and the rules for each example, by its ID."""
    found = {}
    for key, name, title, look, numbering, colour, intro, chosen in _EXAMPLES:
        rules = tuple(Rule(title=_RULES[rule][2], text=_RULES[rule][3], emoji=_RULES[rule][1]) for rule in chosen)
        found[key] = name, RuleSet(
            title=title, intro=intro, look=look, numbering=numbering, colour=colour, rules=rules,
        )
    return found
