"""Messages to start from. They only hold what is different from an empty message."""


def _button(label: str, answer: str = "", emoji: str = "", style: str = "secondary", **more) -> dict:
    return {"kind": "press", "label": label, "emoji": emoji, "style": style, "answer": answer, **more}


def _text(*lines: str) -> dict:
    return {"type": "text", "text": "\n".join(lines)}


LINE = {"type": "line"}

TEMPLATES = (
    {
        "title": "Announcement", "icon": "📢", "about": "An embed with a title, a text and the time it was posted.",
        "message": {
            "layout": "classic",
            "embeds": [{
                "title": "📢 Something new on {server}", "colour": "#5865f2", "timestamp": "now",
                "description": "Write here what is new, and why it matters to your members.\n\n"
                               "**What changes**\n- The first change\n- The second change",
                "footer": "{server}", "footer_icon": "{server_icon}",
            }],
        },
    },
    {
        "title": "Server guide", "icon": "🧭", "about": "A card with a menu. Each choice answers only the member.",
        "message": {
            "layout": "cards",
            "blocks": [{"type": "group", "colour": "#57f287", "blocks": [
                {"type": "section", "beside": "picture", "picture": "{server_icon}",
                 "text": "# Welcome to {server}\nWe are {members} members. Choose below what you would like to know."},
                LINE,
                {"type": "menu", "placeholder": "What would you like to know?", "options": [
                    {"label": "How do I start?", "emoji": "🚀", "description": "Your first steps here",
                     "answer": "Hi {user}! Read the rules first, then say hello in the chat."},
                    {"label": "Who can help me?", "emoji": "🙋", "description": "How to reach the team",
                     "answer": "Mention somebody from the team, or open a ticket."},
                    {"label": "What happens here?", "emoji": "🎉", "description": "Events and giveaways",
                     "answer": "We play together every weekend. Look at the events to take part."},
                ]},
            ]}],
        },
    },
    {
        "title": "Questions and answers", "icon": "❓", "about": "Buttons with questions. The answers are private.",
        "message": {
            "layout": "classic",
            "embeds": [{"title": "❓ Frequently asked questions", "colour": "#fee75c",
                        "description": "Press a question. Only you can see the answer."}],
            "rows": [{"type": "buttons", "buttons": [
                _button("How do I get roles?", "Choose them in the channel for roles."),
                _button("Can I invite friends?", "Yes, please do! Everybody who follows the rules is welcome."),
                _button("How do I report somebody?", "Write to the team, and add a screenshot if you can.",
                        style="danger"),
            ]}],
        },
    },
    {
        "title": "Live server numbers", "icon": "📊", "about": "Counts members and boosts, and stays up to date.",
        "message": {
            "layout": "cards", "live": True,
            "blocks": [{"type": "group", "colour": "#eb459e", "blocks": [
                _text("## 📊 {server} in numbers"), LINE,
                _text("👥 **{members}** members", "🚀 **{boosts}** boosts", "💬 **{channels}** channels"), LINE,
                _text("-# Last change: {updated}"),
            ]}],
        },
    },
    {
        "title": "Changelog", "icon": "🛠️", "about": "What was added, changed and fixed, each in its own part.",
        "message": {
            "layout": "cards",
            "blocks": [{"type": "group", "colour": "#5865f2", "blocks": [
                _text("# Version 1.1", "-# Released on {today}"), LINE,
                _text("### ✨ Added", "- Something new"), _text("### 🔧 Changed", "- Something that works better now"),
                _text("### 🐛 Fixed", "- Something that did not work"),
            ]}],
        },
    },
    {
        "title": "Partner or project", "icon": "🤝", "about": "Shows a project with a picture and a link.",
        "message": {
            "layout": "cards",
            "blocks": [{"type": "group", "colour": "#3498db", "blocks": [
                {"type": "section", "beside": "picture", "picture": "{server_icon}",
                 "text": "## Name of the project\nOne or two sentences about what makes it special."},
                LINE,
                {"type": "buttons", "buttons": [
                    {"kind": "link", "label": "Website", "emoji": "🌐", "url": "https://example.com"}]},
            ]}],
        },
    },
    {
        "title": "Notification roles", "icon": "🔔", "about": "Buttons that give a role and take it back.",
        "message": {
            "layout": "classic",
            "embeds": [{"title": "🔔 What would you like to hear about?", "colour": "#f1c40f",
                        "description": "Press a button to get the role, and again to give it back."}],
            "rows": [{"type": "buttons", "buttons": [
                _button("News", emoji="📰"), _button("Events", emoji="📅"), _button("Giveaways", emoji="🎁")]}],
        },
    },
)
