"""Fixed replies the bot writes itself (never the model). Kannada wording needs a native check.

Every member, asker or approver, gets their own language, from the gate's member lookup.
"""

LANGS = ("en", "kn")

TRY_AGAIN = {
    "en": "Sorry, something went wrong. Nothing was ordered. Please try again.",
    "kn": "ಕ್ಷಮಿಸಿ, ಏನೋ ತಪ್ಪಾಯಿತು. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ. ದಯವಿಟ್ಟು ಮತ್ತೆ ಪ್ರಯತ್ನಿಸಿ.",
}
NOT_UNDERSTOOD = {
    "en": "I did not understand. Please tell me the items again, or say help to see what I can do.",
    "kn": "ನನಗೆ ಅರ್ಥವಾಗಲಿಲ್ಲ. ದಯವಿಟ್ಟು ವಸ್ತುಗಳನ್ನು ಮತ್ತೆ ಹೇಳಿ, ಅಥವಾ ನಾನು ಏನು ಮಾಡಬಹುದು ಎಂದು ತಿಳಿಯಲು ಸಹಾಯ ಎಂದು ಹೇಳಿ.",
}
PIN_HELP = {
    "en": '📌 Tip: Send "help" anytime to see all Ordr commands.',
    "kn": '📌 ಸಲಹೆ: Ordr ನ ಎಲ್ಲಾ ಆದೇಶಗಳನ್ನು ನೋಡಲು ಯಾವಾಗ ಬೇಕಾದರೂ "ಸಹಾಯ" ಅಥವಾ "help" ಎಂದು ಕಳುಹಿಸಿ.',
}
# "help" (PRD v1.5 s. 9E): every command, by role. Code-written, also spoken for voice-on askers.
# Plain text on purpose: Telegram shows no markdown, so no *bold*. Emoji headers are dropped from
# the voice note (tts.strip_emoji). Each command on its own line, what it does indented below.
HELP_ASKER = {
    "en": "📖 Ordr help\n"
    "Send a voice note or type. Tap the buttons I send.\n"
    "\n"
    "🛒 ORDERING\n"
    "• Your items\n"
    "   Say or type what you need. Example: 2 packets of milk and 5 kg atta\n"
    "• the usual\n"
    "   Your usual brand, the one you chose before\n"
    "• same as last time\n"
    "   Your last order again\n"
    "\n"
    "✅ ON THE LIST I SEND YOU\n"
    "• Confirm: send it to your approver\n"
    "• Add item: add more to the same order\n"
    "• Stop: cancel it\n"
    "• After Confirm: Change it, mark it urgent, or Stop, until it is approved\n"
    "\n"
    "🚚 AFTER YOU ORDER\n"
    "• where is my order\n"
    "   What is happening with it now\n"
    "• problem\n"
    "   Something missing, wrong or damaged after delivery\n"
    "• urgent\n"
    "   Tell your approver a waiting order is urgent\n"
    "\n"
    "📅 DAILY LIST\n"
    "• daily\n"
    "   See, pause or change the time of your daily list\n"
    "• set milk and bread as my daily list\n"
    "   Save items I suggest to you each day\n"
    "\n"
    "⚙️ SETTINGS\n"
    "• language: English or Kannada\n"
    "• voice: voice notes on or off\n"
    "• my settings: your name, approver, address and limits\n"
    "• approver: who gets your orders first\n"
    "• forget: clear the brands I remember for you\n"
    "• share: a link to tell a friend about Ordr\n"
    "\n"
    "🔒 Nothing is bought until your approver approves and pays.",
    "kn": "📖 Ordr ಸಹಾಯ\n"
    "ಧ್ವನಿ ಸಂದೇಶ ಕಳುಹಿಸಿ ಅಥವಾ ಟೈಪ್ ಮಾಡಿ. ನಾನು ಕಳುಹಿಸುವ ಬಟನ್‌ಗಳನ್ನು ಒತ್ತಿ.\n"
    "\n"
    "🛒 ಆರ್ಡರ್ ಮಾಡುವುದು\n"
    "• ನಿಮ್ಮ ವಸ್ತುಗಳು\n"
    "   ಬೇಕಾದುದನ್ನು ಹೇಳಿ ಅಥವಾ ಬರೆಯಿರಿ. ಉದಾಹರಣೆ: 2 ಪ್ಯಾಕೆಟ್ ಹಾಲು, 5 ಕೆಜಿ ಗೋಧಿ ಹಿಟ್ಟು\n"
    "• ಎಂದಿನದು\n"
    "   ನೀವು ಹಿಂದೆ ಆರಿಸಿದ ನಿಮ್ಮ ಎಂದಿನ ಬ್ರ್ಯಾಂಡ್\n"
    "• ಹಿಂದಿನ ಸಲದ ಹಾಗೆ\n"
    "   ನಿಮ್ಮ ಕೊನೆಯ ಆರ್ಡರ್ ಮತ್ತೆ\n"
    "\n"
    "✅ ನಾನು ಕಳುಹಿಸುವ ಪಟ್ಟಿಯಲ್ಲಿ\n"
    "• ✅ ಸರಿ, ಮುಂದುವರಿಸಿ: ನಿಮ್ಮ ಒಪ್ಪಿಗೆದಾರರಿಗೆ ಕಳುಹಿಸಿ\n"
    "• ➕ ಇನ್ನೂ ಸೇರಿಸಿ: ಅದೇ ಆರ್ಡರ್‌ಗೆ ಇನ್ನಷ್ಟು ಸೇರಿಸಿ\n"
    "• ❌ ನಿಲ್ಲಿಸಿ: ರದ್ದುಮಾಡಿ\n"
    "• ಒಪ್ಪಿಗೆಗೆ ಕಳುಹಿಸಿದ ನಂತರ: ಒಪ್ಪಿಗೆ ಸಿಗುವವರೆಗೆ ✏ ಬದಲಿಸಿ, ⚡ ತುರ್ತು ಅಥವಾ ❌ ನಿಲ್ಲಿಸಿ\n"
    "\n"
    "🚚 ಆರ್ಡರ್ ಮಾಡಿದ ನಂತರ\n"
    "• ಆರ್ಡರ್ ಎಲ್ಲಿದೆ\n"
    "   ಈಗ ನಿಮ್ಮ ಆರ್ಡರ್ ಸ್ಥಿತಿ ಏನಿದೆ\n"
    "• ಸಮಸ್ಯೆ\n"
    "   ತಲುಪಿದ ನಂತರ ಏನಾದರೂ ಕಾಣೆ, ತಪ್ಪು ಅಥವಾ ಹಾಳಾಗಿದ್ದರೆ\n"
    "• ತುರ್ತು\n"
    "   ಕಾಯುತ್ತಿರುವ ಆರ್ಡರ್ ತುರ್ತು ಎಂದು ಒಪ್ಪಿಗೆದಾರರಿಗೆ ತಿಳಿಸಿ\n"
    "\n"
    "📅 ದೈನಂದಿನ ಪಟ್ಟಿ\n"
    "• ದೈನಂದಿನ ಪಟ್ಟಿ\n"
    "   ನಿಮ್ಮ ದೈನಂದಿನ ಪಟ್ಟಿ ನೋಡಿ, ನಿಲ್ಲಿಸಿ ಅಥವಾ ಸಮಯ ಬದಲಿಸಿ\n"
    "• ಹಾಲು ಮತ್ತು ಬ್ರೆಡ್ ದೈನಂದಿನ ಪಟ್ಟಿಗೆ ಸೇರಿಸಿ\n"
    "   ಪ್ರತಿದಿನ ನಾನು ಸೂಚಿಸುವ ವಸ್ತುಗಳನ್ನು ಉಳಿಸಿ\n"
    "\n"
    "⚙️ ಸೆಟ್ಟಿಂಗ್ಸ್\n"
    "• ಭಾಷೆ: ಇಂಗ್ಲಿಷ್ ಅಥವಾ ಕನ್ನಡ\n"
    "• ಧ್ವನಿ: ಧ್ವನಿ ಸಂದೇಶ ಆನ್ ಅಥವಾ ಆಫ್\n"
    "• ನನ್ನ ಸೆಟ್ಟಿಂಗ್ಸ್: ನಿಮ್ಮ ಹೆಸರು, ಒಪ್ಪಿಗೆದಾರರು, ವಿಳಾಸ, ಮಿತಿಗಳು\n"
    "• ಒಪ್ಪಿಗೆದಾರ: ನಿಮ್ಮ ಆರ್ಡರ್ ಮೊದಲು ಯಾರಿಗೆ ಹೋಗಬೇಕು\n"
    "• ಮರೆತುಬಿಡಿ: ನಾನು ನೆನಪಿಟ್ಟ ಬ್ರ್ಯಾಂಡ್‌ಗಳನ್ನು ಅಳಿಸಿ\n"
    "• ಹಂಚಿಕೊಳ್ಳಿ: ಸ್ನೇಹಿತರಿಗೆ Ordr ಬಗ್ಗೆ ತಿಳಿಸಲು ಲಿಂಕ್\n"
    "\n"
    "🔒 ನಿಮ್ಮ ಒಪ್ಪಿಗೆದಾರರು ಒಪ್ಪಿ ಪಾವತಿಸುವವರೆಗೆ ಏನನ್ನೂ ಖರೀದಿಸುವುದಿಲ್ಲ.",
}
HELP_APPROVER = {
    "en": "📖 Ordr help\n"
    "Type a command, or send it as a voice note.\n"
    "\n"
    "🧾 ON EACH ORDER CARD\n"
    "• Approve and pay: place the order, then Pay or Don't pay\n"
    "• Open in store: check or edit the cart in the store app\n"
    "• Reject: the order is not placed\n"
    "Typing yes or no never approves anything.\n"
    "\n"
    "👥 PEOPLE\n"
    "• add\n"
    "   Invite someone to order. Then share their contact\n"
    "• add backup\n"
    "   A second approver, for when you do not answer\n"
    "• remove\n"
    "   Take someone off\n"
    "\n"
    "💰 LIMITS\n"
    "• limits\n"
    "   See your caps and reminder time\n"
    "• order cap 2000 / day cap 1000 / month cap 8000\n"
    "   Change a cap in rupees. day off: no daily cap\n"
    "• reminder 15\n"
    "   Remind me after 15 minutes (5 to 30)\n"
    "• cash cap 300 / cash off\n"
    "   Emergency cash on delivery, only after Urgent\n"
    "Nothing changes until you tap Save.\n"
    "\n"
    "📅 DAILY LISTS\n"
    "• daily\n"
    "   See, pause or change the time of each asker's daily list\n"
    "\n"
    "⚙️ SETTINGS AND RECORDS\n"
    "• language: English or Kannada\n"
    "• voice: voice notes on or off\n"
    "• my settings: your household and address\n"
    "• log: the latest audit log entries\n"
    "• share: a link to tell a friend about Ordr",
    "kn": "📖 Ordr ಸಹಾಯ\n"
    "ಆದೇಶವನ್ನು ಟೈಪ್ ಮಾಡಿ ಅಥವಾ ಧ್ವನಿ ಸಂದೇಶವಾಗಿ ಕಳುಹಿಸಿ.\n"
    "\n"
    "🧾 ಪ್ರತಿ ಆರ್ಡರ್ ಕಾರ್ಡ್‌ನಲ್ಲಿ\n"
    "• ✅ ಒಪ್ಪಿ, ಪಾವತಿಸಿ: ಆರ್ಡರ್ ಮಾಡಿ, ನಂತರ 💳 ಪಾವತಿಸಿ ಅಥವಾ ❌ ಪಾವತಿಸಬೇಡಿ\n"
    "• 🛒 ಅಂಗಡಿಯಲ್ಲಿ ನೋಡಿ: ಅಂಗಡಿ ಆ್ಯಪ್‌ನಲ್ಲಿ ಕಾರ್ಟ್ ನೋಡಿ ಅಥವಾ ಬದಲಿಸಿ\n"
    "• ❌ ತಿರಸ್ಕರಿಸಿ: ಆರ್ಡರ್ ಮಾಡುವುದಿಲ್ಲ\n"
    "ಹೌದು ಅಥವಾ ಇಲ್ಲ ಎಂದು ಟೈಪ್ ಮಾಡಿದರೆ ಒಪ್ಪಿದಂತೆ ಆಗುವುದಿಲ್ಲ.\n"
    "\n"
    "👥 ಜನರು\n"
    "• add (ಸೇರಿಸಿ)\n"
    "   ಆರ್ಡರ್ ಮಾಡಲು ಯಾರನ್ನಾದರೂ ಆಹ್ವಾನಿಸಿ. ನಂತರ ಅವರ ಸಂಪರ್ಕ ಹಂಚಿಕೊಳ್ಳಿ\n"
    "• add backup\n"
    "   ನೀವು ಉತ್ತರಿಸದಿದ್ದಾಗ ಎರಡನೇ ಒಪ್ಪಿಗೆದಾರರು\n"
    "• remove (ತೆಗೆದುಹಾಕಿ)\n"
    "   ಯಾರನ್ನಾದರೂ ತೆಗೆಯಿರಿ\n"
    "\n"
    "💰 ಮಿತಿಗಳು\n"
    "• limits (ಮಿತಿ)\n"
    "   ನಿಮ್ಮ ಮಿತಿಗಳು ಮತ್ತು ನೆನಪಿನ ಸಮಯ ನೋಡಿ\n"
    "• order cap 2000 / day cap 1000 / month cap 8000\n"
    "   ರೂಪಾಯಿಯಲ್ಲಿ ಮಿತಿ ಬದಲಿಸಿ. day off: ದಿನದ ಮಿತಿ ಇಲ್ಲ\n"
    "• reminder 15\n"
    "   15 ನಿಮಿಷದ ನಂತರ ನೆನಪಿಸಿ (5 ರಿಂದ 30)\n"
    "• cash cap 300 / cash off\n"
    "   ತುರ್ತು ಕ್ಯಾಶ್ ಆನ್ ಡೆಲಿವರಿ, ತುರ್ತು ಒತ್ತಿದ ನಂತರ ಮಾತ್ರ\n"
    "✅ ಉಳಿಸಿ ಒತ್ತುವವರೆಗೆ ಏನೂ ಬದಲಾಗುವುದಿಲ್ಲ.\n"
    "\n"
    "📅 ದೈನಂದಿನ ಪಟ್ಟಿಗಳು\n"
    "• ದೈನಂದಿನ ಪಟ್ಟಿ\n"
    "   ಪ್ರತಿಯೊಬ್ಬರ ದೈನಂದಿನ ಪಟ್ಟಿ ನೋಡಿ, ನಿಲ್ಲಿಸಿ ಅಥವಾ ಸಮಯ ಬದಲಿಸಿ\n"
    "\n"
    "⚙️ ಸೆಟ್ಟಿಂಗ್ಸ್ ಮತ್ತು ದಾಖಲೆ\n"
    "• ಭಾಷೆ: ಇಂಗ್ಲಿಷ್ ಅಥವಾ ಕನ್ನಡ\n"
    "• ಧ್ವನಿ: ಧ್ವನಿ ಸಂದೇಶ ಆನ್ ಅಥವಾ ಆಫ್\n"
    "• ನನ್ನ ಸೆಟ್ಟಿಂಗ್ಸ್: ನಿಮ್ಮ ಮನೆ ಮತ್ತು ವಿಳಾಸ\n"
    "• log: ಆಡಿಟ್ ಲಾಗ್‌ನ ಕೊನೆಯ ಸಾಲುಗಳು\n"
    "• ಹಂಚಿಕೊಳ್ಳಿ: ಸ್ನೇಹಿತರಿಗೆ Ordr ಬಗ್ಗೆ ತಿಳಿಸಲು ಲಿಂಕ್",
}
HELP_WORDS = frozenset(
    {
        "help",
        "commands",
        "command",
        "menu",
        "options",
        "what can you do",
        "how do i use this",
        "how to use",
        "how does this work",
        "ಸಹಾಯ",
        "ಸಹಾಯ ಬೇಕು",
        "ಏನು ಮಾಡಬಹುದು",
    }
)
# "share" / "invite a friend" (PRD v1.5 s. 9E): code-written home page link, no rewards.
SHARE_WORDS = frozenset(
    {
        "share",
        "share ordr",
        "invite",
        "invite a friend",
        "invite friend",
        "invite friends",
        "refer",
        "refer a friend",
        "share link",
        # TODO(Farzin): check Kannada share phrases
        "ಹಂಚಿಕೊಳ್ಳಿ",
        "ಸ್ನೇಹಿತರನ್ನು ಆಹ್ವಾನಿಸಿ",
    }
)
SHARE_WITH_LINK = {
    "en": "🛒 Ordr: groceries by voice, with family approval\n\n"
    "Send a voice note in English or Kannada to build a grocery order. Ordr reads it back, "
    "and the family approver approves and pays with one tap before anything is bought.\n\n"
    "Try Ordr here:\n{url}",
    # TODO(Farzin): check Kannada share message
    "kn": "🛒 Ordr: ಕುಟುಂಬದ ಒಪ್ಪಿಗೆಯೊಂದಿಗೆ ಧ್ವನಿ ಮೂಲಕ ದಿನಸಿ ಆರ್ಡರ್\n\n"
    "ಕನ್ನಡ ಅಥವಾ ಇಂಗ್ಲಿಷ್‌ನಲ್ಲಿ ಧ್ವನಿ ಸಂದೇಶ ಕಳುಹಿಸಿ ದಿನಸಿ ಪಟ್ಟಿ ಮಾಡಿ. Ordr ಅದನ್ನು ಓದಿ ಹೇಳುತ್ತದೆ, "
    "ಮತ್ತು ಆರ್ಡರ್ ಆಗುವ ಮೊದಲು ಮನೆಯವರು ಒಂದೇ ಒತ್ತಿನಲ್ಲಿ ಒಪ್ಪಿ ಪಾವತಿಸುತ್ತಾರೆ.\n\n"
    "ಇಲ್ಲಿ ಪ್ರಯತ್ನಿಸಿ:\n{url}",
}
SHARE_NO_LINK = {
    "en": "🛒 Ordr: groceries by voice, with family approval\n\n"
    "Send a voice note in English or Kannada to build a grocery order. Ordr reads it back, "
    "and the family approver approves and pays with one tap before anything is bought.\n\n"
    "Ask the person who set up Ordr for the home page link to share.",
    # TODO(Farzin): check Kannada share fallback message
    "kn": "🛒 Ordr: ಕುಟುಂಬದ ಒಪ್ಪಿಗೆಯೊಂದಿಗೆ ಧ್ವನಿ ಮೂಲಕ ದಿನಸಿ ಆರ್ಡರ್\n\n"
    "ಕನ್ನಡ ಅಥವಾ ಇಂಗ್ಲಿಷ್‌ನಲ್ಲಿ ಧ್ವನಿ ಸಂದೇಶ ಕಳುಹಿಸಿ ದಿನಸಿ ಪಟ್ಟಿ ಮಾಡಿ. Ordr ಅದನ್ನು ಓದಿ ಹೇಳುತ್ತದೆ, "
    "ಮತ್ತು ಆರ್ಡರ್ ಆಗುವ ಮೊದಲು ಮನೆಯವರು ಒಂದೇ ಒತ್ತಿನಲ್ಲಿ ಒಪ್ಪಿ ಪಾವತಿಸುತ್ತಾರೆ.\n\n"
    "ಹಂಚಿಕೊಳ್ಳಲು ಮುಖಪುಟದ ಲಿಂಕ್‌ಗಾಗಿ Ordr ಹೊಂದಿಸಿದವರನ್ನು ಕೇಳಿ.",
}
VOICE_SOON = {
    "en": "Voice notes are coming next. For now, please type your order.",
    "kn": "ಧ್ವನಿ ಸಂದೇಶ ಮುಂದಿನ ಹಂತದಲ್ಲಿ ಬರುತ್ತದೆ. ಈಗ ದಯವಿಟ್ಟು ಆರ್ಡರ್ ಟೈಪ್ ಮಾಡಿ.",
}
I_HEARD = {
    "en": "I heard: {transcript}",
    "kn": "ನಾನು ಕೇಳಿಸಿಕೊಂಡದ್ದು: {transcript}",
}
VOICE_TOO_LONG = {
    "en": "Please send shorter voice notes.",
    "kn": "ದಯವಿಟ್ಟು ಚಿಕ್ಕ ಧ್ವನಿ ಸಂದೇಶ ಕಳುಹಿಸಿ.",
}
VOICE_FAILED = {
    "en": "I could not hear that clearly. Please try again.",
    "kn": "ಅದು ಸರಿಯಾಗಿ ಕೇಳಿಸಲಿಲ್ಲ. ದಯವಿಟ್ಟು ಮತ್ತೆ ಪ್ರಯತ್ನಿಸಿ.",
}
# The approver's reply to any text that is not a command (a greeting too). Same layout as help.
# TODO(Farzin): check the regrouped Kannada lines below.
KID_TEXT = {
    "en": "🔘 I only act on the buttons on your cards.\n"
    "Typing yes or no does not approve anything.\n"
    "\n"
    "• add: invite someone to order\n"
    "• remove: remove someone\n"
    "• limits, daily, language, voice, log\n"
    "\n"
    "Send help anytime to see everything.",
    "kn": "🔘 ನಾನು ನಿಮ್ಮ ಕಾರ್ಡ್‌ಗಳಲ್ಲಿನ ಬಟನ್‌ಗಳಿಗೆ ಮಾತ್ರ ಕೆಲಸ ಮಾಡುತ್ತೇನೆ.\n"
    "ಹೌದು ಅಥವಾ ಇಲ್ಲ ಎಂದು ಟೈಪ್ ಮಾಡಿದರೆ ಒಪ್ಪಿದಂತೆ ಆಗುವುದಿಲ್ಲ.\n"
    "\n"
    "• add (ಅಥವಾ ಸೇರಿಸಿ): ಯಾರನ್ನಾದರೂ ಸೇರಿಸಲು\n"
    "• remove (ಅಥವಾ ತೆಗೆದುಹಾಕಿ): ತೆಗೆಯಲು\n"
    "• ಮಿತಿ, ದೈನಂದಿನ ಪಟ್ಟಿ, ಭಾಷೆ, ಧ್ವನಿ, log\n"
    "\n"
    "ಎಲ್ಲವನ್ನೂ ನೋಡಲು ಸಹಾಯ ಎಂದು ಯಾವಾಗ ಬೇಕಾದರೂ ಕಳುಹಿಸಿ.",
}
JOIN_DECLINED = (
    "Okay, you were not added to Ordr. If you tapped No by mistake, ask your family to invite "
    "you again.\n"
    "ಸರಿ, ನಿಮ್ಮನ್ನು Ordr ಗೆ ಸೇರಿಸಿಲ್ಲ. ತಪ್ಪಾಗಿ ಬೇಡ ಒತ್ತಿದ್ದರೆ, ಮತ್ತೆ ಆಹ್ವಾನಿಸಲು ನಿಮ್ಮ ಮನೆಯವರಿಗೆ ಹೇಳಿ."
)
JOIN_STALE = (
    "This Join button is no longer active. Send hi here to get a fresh one (or ask your family "
    "to invite you again if 24 hours passed).\n"
    "ಈ Join ಬಟನ್ ಹಳೆಯದಾಗಿದೆ. ಹೊಸ ಬಟನ್ ಪಡೆಯಲು ಇಲ್ಲಿ hi ಕಳುಹಿಸಿ."
)
ALREADY_JOINED = {
    "en": "✅ You have already joined Ordr.\n"
    "Send a voice note or message with the groceries you need.\n"
    "\n"
    "Send language or voice to update your settings.",
    "kn": "✅ ನೀವು ಈಗಾಗಲೇ Ordr ಗೆ ಸೇರಿದ್ದೀರಿ.\n"
    "ನಿಮಗೆ ಬೇಕಾದ ದಿನಸಿಯನ್ನು ಧ್ವನಿ ಸಂದೇಶ ಅಥವಾ ಬರಹದಲ್ಲಿ ಕಳುಹಿಸಿ.\n"
    "\n"
    "ಸೆಟ್ಟಿಂಗ್ ಬದಲಾಯಿಸಲು ಭಾಷೆ ಅಥವಾ ಧ್ವನಿ ಎಂದು ಕಳುಹಿಸಿ.",
}
# The asker's reply to a greeting. Also spoken: tts.strip_emoji drops the emoji.
WELCOME_ASKER = {
    "en": "👋 Hello!\n"
    "Send a voice note or message with the groceries you need.\n"
    'For example: "2 packets of milk and 5 kg atta".\n'
    "\n"
    "Your family approver will review, approve and pay before anything is ordered.\n"
    "\n"
    "Send language, voice or help anytime.",
    "kn": "👋 ನಮಸ್ಕಾರ!\n"
    "ನಿಮಗೆ ಬೇಕಾದ ದಿನಸಿಯನ್ನು ಧ್ವನಿ ಸಂದೇಶ ಅಥವಾ ಬರಹದಲ್ಲಿ ಕಳುಹಿಸಿ.\n"
    'ಉದಾಹರಣೆಗೆ: "2 ಪ್ಯಾಕೆಟ್ ಹಾಲು, 5 ಕೆಜಿ ಗೋಧಿ ಹಿಟ್ಟು".\n'
    "\n"
    "ಆರ್ಡರ್ ಆಗುವ ಮೊದಲು ನಿಮ್ಮ ಮನೆಯವರು ಒಪ್ಪಿ ಪಾವತಿಸುತ್ತಾರೆ.\n"
    "\n"
    "ಭಾಷೆ, ಧ್ವನಿ ಅಥವಾ ಸಹಾಯ ಎಂದು ಯಾವಾಗ ಬೇಕಾದರೂ ಕಳುಹಿಸಿ.",
}
GREETING_WORDS = frozenset(
    {
        "hi",
        "hii",
        "hello",
        "hey",
        "start",
        "namaste",
        "namaskara",
        "ನಮಸ್ಕಾರ",
        "ಹಾಯ್",
        "ಹಲೋ",
    }
)
BUTTON_STALE = {
    "en": "This button is no longer active.",
    "kn": "ಈ ಬಟನ್ ಈಗ ಕೆಲಸ ಮಾಡುವುದಿಲ್ಲ.",
}
PRESS_FAILED = {
    "en": "Something went wrong, and nothing was ordered. Please try again.",
    "kn": "ಏನೋ ತಪ್ಪಾಯಿತು, ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ. ದಯವಿಟ್ಟು ಮತ್ತೆ ಪ್ರಯತ್ನಿಸಿ.",
}
GATE_DOWN = {
    "en": "I cannot reach Ordr right now. Nothing was ordered. Please try again in a minute.",
    "kn": "ಈಗ Ordr ಸಿಗುತ್ತಿಲ್ಲ. ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ. ಒಂದು ನಿಮಿಷದ ನಂತರ ಮತ್ತೆ ಪ್ರಯತ್ನಿಸಿ.",
}
SAY_ORDER_AGAIN = {
    "en": "Please say the order again.",
    "kn": "ದಯವಿಟ್ಟು ಆರ್ಡರ್ ಅನ್ನು ಮತ್ತೆ ಹೇಳಿ.",
}
SAY_IT_AGAIN = {
    "en": "Please say it again.",
    "kn": "ದಯವಿಟ್ಟು ಮತ್ತೆ ಹೇಳಿ.",
}
LIST_BUTTON = {
    "en": "Choose",
    "kn": "ಆಯ್ಕೆಮಾಡಿ",
}

# Telegram Mini App button under "Open in store" messages. A link, never a press
OPEN_STORE = {
    "en": "🛒 Open store",
    "kn": "🛒 ಅಂಗಡಿ ತೆರೆಯಿರಿ",
}

# Words that ask for the settings buttons. Exact, after trimming and lower case. The word only
# shows the buttons: nothing changes until the member taps one (rule 2).
ASK_WORDS = {
    "language": "lang",
    "ಭಾಷೆ": "lang",
    "voice": "voice",
    "ಧ್ವನಿ": "voice",
    # Askers only: the Forget / Keep buttons for their item memory (PRD v1.5 s. 7).
    "forget": "forget",
    "ಮರೆತುಬಿಡಿ": "forget",
    # Any member: make or end a key for an outside AI agent (PRD v1.5 s. 11). The approver's
    # own key is one tap. Kannada wording needs a check by a Kannada speaker.
    "connect ai": "agent_on",
    "ಎಐ ಸಂಪರ್ಕಿಸಿ": "agent_on",
    "disconnect ai": "agent_off",
    "ಎಐ ಸಂಪರ್ಕ ತೆಗೆಯಿರಿ": "agent_off",
    # Askers only: report a problem with their latest delivered order (PRD v1.5 s. 9D).
    # TODO(Farzin): check the Kannada and add what families really say.
    "problem": "problem",
    "report problem": "problem",
    "report a problem": "problem",
    "there is a problem": "problem",
    "ಸಮಸ್ಯೆ": "problem",
    "ಸಮಸ್ಯೆ ಇದೆ": "problem",
    # Askers only: mark the order waiting for the approver as urgent (PRD v1.5 s. 9E).
    "urgent": "urgent",
    "its urgent": "urgent",
    "it is urgent": "urgent",
    "emergency": "urgent",
    "ಅರ್ಜೆಂಟ್": "urgent",
    "ತುರ್ತು": "urgent",
    # Askers only: pick preferred approver or manage daily routine.
    "approver": "approver",
    "ಒಪ್ಪಿಗೆದಾರ": "approver",
    "daily": "daily",
    "daily list": "daily",
    "daily lists": "daily",
    "routines": "daily",
    "daily order": "daily",
    "subscription": "daily",
    "ದೈನಂದಿನ ಪಟ್ಟಿ": "daily",
    # Any member: what Ordr knows about them (PRD v1.5 s. 9E). Read only.
    "settings": "settings",
    "my settings": "settings",
    "show settings": "settings",
    "ಸೆಟ್ಟಿಂಗ್ಸ್": "settings",
    "ನನ್ನ ಸೆಟ್ಟಿಂಗ್ಸ್": "settings",
    "ಸೆಟ್ಟಿಂಗ್": "settings",
}
# Ask words only an asker may use. From the approver they get the approver's fixed reply.
ASKER_ONLY = frozenset({"forget", "problem", "urgent", "approver"})
# A photo outside a problem report (PRD v1.5 s. 9D). TODO(Farzin): check the Kannada.
PHOTO_NOT_NOW = {
    "en": 'I use photos only for a problem with a delivered order. To report one, say "problem".',
    "kn": 'ತಲುಪಿದ ಆರ್ಡರ್‌ನಲ್ಲಿ ಸಮಸ್ಯೆ ಇದ್ದಾಗ ಮಾತ್ರ ಫೋಟೋ ಬಳಸುತ್ತೇನೆ. ತಿಳಿಸಲು "ಸಮಸ್ಯೆ" ಎಂದು ಹೇಳಿ.',
}


# "Same as last time" (PRD v1.5 s. 7), askers only. Matched after `_reorder_words`: lower
# case, punctuation to spaces, one space between words. Add variants heard in real voice notes.
REORDER_PHRASES = frozenset(
    {
        "same as last time",
        "same as the last time",
        "same as last order",
        "same as my last order",
        "same order again",
        "repeat last order",
        "repeat my last order",
        "ಹಿಂದಿನ ಸಲದ ಹಾಗೆ",
        "ಹಿಂದಿನ ಸಲದ ಹಾಗೇ",
        "ಹಿಂದಿನ ಸಲದಂತೆ",
        "ಹಿಂದಿನ ಸಲದ ತರಹ",
        "ಕಳೆದ ಸಲದ ಹಾಗೆ",
        "ಕಳೆದ ಸಲದ ಹಾಗೇ",
        "ಕಳೆದ ಸಲದಂತೆ",
        "ಕಳೆದ ಸಲದ ತರಹ",
    }
)
# Polite words that may stand around the phrase and still make it the whole message.
REORDER_POLITE = frozenset({"please", "pls", "ದಯವಿಟ್ಟು"})
# Only these become spaces. Not a regex class: Kannada vowel signs are not "word" characters.
# Code points: en and em dash, ellipsis, Devanagari danda, full-width ? ! and comma.
_WIDE_PUNCT = "".join(map(chr, (0x2013, 0x2014, 0x2026, 0x0964, 0xFF1F, 0xFF01, 0xFF0C)))
_REORDER_PUNCT = str.maketrans({ch: " " for ch in ".,!?;:'\"()[]-|" + _WIDE_PUNCT})


def _reorder_words(text: str) -> str:
    return " ".join(text.lower().translate(_REORDER_PUNCT).split())


def reorder_kind(text: str | None) -> str | None:
    """ "exact" if the message is only a reorder phrase (polite words allowed), "contains" if a
    phrase is in it with other words ("same as last time but no sugar"), else None.

    Whole words only: the phrase must stand between spaces or the ends of the message."""
    if text is None:
        return None
    words = _reorder_words(text)
    if not words:
        return None
    core = [w for w in words.split() if w not in REORDER_POLITE]
    if " ".join(core) in REORDER_PHRASES:
        return "exact"
    padded = f" {words} "
    if any(f" {phrase} " in padded for phrase in REORDER_PHRASES):
        return "contains"
    return None


# "Where is my order" (PRD v1.5 s. 9C), askers only. The whole message must be one of these,
# after `_reorder_words` and dropping polite words. The gate answers, never the model.
# Add variants heard in real voice notes.
TRACK_PHRASES = frozenset(
    {
        "where is my order",
        "where s my order",  # where's, after punctuation becomes a space
        "wheres my order",
        "where is the order",
        "where is our order",
        "where is my delivery",
        "order status",
        "my order status",
        "status of my order",
        "track my order",
        "track order",
        "when will my order come",
        # TODO(Farzin): check these Kannada phrases and add what families really say.
        "ಆರ್ಡರ್ ಎಲ್ಲಿದೆ",
        "ನನ್ನ ಆರ್ಡರ್ ಎಲ್ಲಿದೆ",
        "ಆರ್ಡರ್ ಎಲ್ಲಿ ಇದೆ",
        "ನನ್ನ ಆರ್ಡರ್ ಎಲ್ಲಿ ಇದೆ",
        "ಆರ್ಡರ್ ಎಲ್ಲಿ ಬಂತು",
        "ಆರ್ಡರ್ ಯಾವಾಗ ಬರುತ್ತೆ",
        "ಆರ್ಡರ್ ಯಾವಾಗ ಬರುತ್ತದೆ",
        "ಆರ್ಡರ್ ಸ್ಥಿತಿ",
    }
)


# Also a short message of only a "where" word, an order word and filler (PRD v1.5 s. 9E):
# "where is my delivery bro", "order yelli". Any other word ("where is the atta", "where is my
# order of milk") goes to the model, which can hand it to the status or problem step.
TRACK_WHERE = frozenset({"where", "wheres", "status", "track", "yelli", "elli", "ಎಲ್ಲಿ", "ಎಲ್ಲಿದೆ"})
TRACK_ORDER = frozenset(
    {"order", "delivery", "parcel", "package", "groceries", "ಆರ್ಡರ್", "ಡೆಲಿವರಿ", "ಪಾರ್ಸೆಲ್"}
)
TRACK_FILLER = frozenset(
    {
        "is",
        "s",
        "my",
        "the",
        "our",
        "a",
        "of",
        "bro",
        "now",
        "yet",
        "today",
        "still",
        "hey",
        "hi",
        "ordr",
        "ide",
        "ಇದೆ",
        "ನನ್ನ",
        "ನಮ್ಮ",
    }
)


def is_track(text: str | None) -> bool:
    """True if the message asks where the order is (polite words allowed)."""
    if text is None:
        return False
    core = [w for w in _reorder_words(text).lower().split() if w not in REORDER_POLITE]
    if not core:
        return False
    if " ".join(core) in TRACK_PHRASES:
        return True
    words = set(core)
    return (
        bool(words & TRACK_WHERE)
        and bool(words & TRACK_ORDER)
        and words <= TRACK_WHERE | TRACK_ORDER | TRACK_FILLER
    )


def is_help(text: str | None) -> bool:
    """True for "help", "commands", "what can you do" and the Kannada words."""
    if text is None:
        return False
    return " ".join(_reorder_words(text).lower().split()) in HELP_WORDS


def is_share(text: str | None) -> bool:
    """True for "share", "invite a friend" and the Kannada phrases (PRD v1.5 s. 9E)."""
    if text is None:
        return False
    return " ".join(_reorder_words(text).lower().split()) in SHARE_WORDS


def share_text(lang: str, home_url: str) -> str:
    """Code-written share message with the home page link (or a fallback if unset). No rewards."""
    if home_url:
        return pick(SHARE_WITH_LINK, lang).format(url=home_url)
    return pick(SHARE_NO_LINK, lang)


def ask_kind(text: str | None) -> str | None:
    """`lang`, `voice`, `forget`, `agent_on`, `agent_off` or `problem` if the text is one of
    the ask words, else None."""
    if text is None:
        return None
    word = text.strip().strip(".!?").strip().lower()
    return ASK_WORDS.get(word)


def is_greeting(text: str | None) -> bool:
    """True for a short greeting or help request from an active asker."""
    if text is None:
        return False
    word = " ".join(text.split()).strip(".!?").lower()
    return word in GREETING_WORDS


BARE_CONFIRM_WORDS = frozenset(
    {
        "yes",
        "ok",
        "okay",
        "confirm",
        "confirmed",
        "go ahead",
        "looks good",
        "done",
        "ಹೌದು",
        "ಸರಿ",
        "ಓಕೆ",
    }
)
# Shown immediately if an asker types yes/ok instead of tapping Confirm on an open PREPARED list.
# TODO(Farzin): check Kannada bare-confirm wording.
TAP_CONFIRM_HINT = {
    "en": "Please tap the Confirm button on the order list above (or Add item / Stop).",
    "kn": "ದಯವಿಟ್ಟು ಮೇಲಿನ ಪಟ್ಟಿಯಲ್ಲಿರುವ ✅ ಸರಿ, ಮುಂದುವರಿಸಿ ಬಟನ್ ಒತ್ತಿ (ಅಥವಾ ➕ ಇನ್ನೂ ಸೇರಿಸಿ / ❌ ನಿಲ್ಲಿಸಿ ಒತ್ತಿ).",
}


def is_bare_confirm(text: str | None) -> bool:
    """True for bare confirmation words typed while a PREPARED order waits for Confirm."""
    if text is None:
        return False
    word = " ".join(text.split()).strip(".!?").lower()
    return word in BARE_CONFIRM_WORDS


# What prepare_order's error codes mean for the parent. One entry per code in TRD section 6.
PREPARE_FAILED: dict[str, dict[str, str]] = {
    "item_not_from_search": {
        "en": "I could not match one of the items to the store, so I did not order anything. "
        "Please tell me the items again.",
        "kn": "ಒಂದು ವಸ್ತುವನ್ನು ಅಂಗಡಿಯಲ್ಲಿ ಹೊಂದಿಸಲು ಆಗಲಿಲ್ಲ, ಆದ್ದರಿಂದ ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ. "
        "ದಯವಿಟ್ಟು ವಸ್ತುಗಳನ್ನು ಮತ್ತೆ ಹೇಳಿ.",
    },
    "order_already_open": {
        "en": "You already have an order waiting. Finish it, or tap Stop on it, before a new one.",
        "kn": "ನಿಮ್ಮ ಒಂದು ಆರ್ಡರ್ ಈಗಾಗಲೇ ಕಾಯುತ್ತಿದೆ. ಹೊಸದನ್ನು ಮಾಡುವ ಮೊದಲು ಅದನ್ನು ಮುಗಿಸಿ, ಅಥವಾ ❌ ನಿಲ್ಲಿಸಿ ಒತ್ತಿ.",
    },
    "over_cap": {
        "en": "This order is over the spending limit set for your family, so I did not order it.",
        "kn": "ಈ ಆರ್ಡರ್ ನಿಮ್ಮ ಕುಟುಂಬಕ್ಕೆ ಹಾಕಿರುವ ಖರ್ಚಿನ ಮಿತಿಗಿಂತ ಹೆಚ್ಚಾಗಿದೆ, ಆದ್ದರಿಂದ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ.",
    },
    "queue_full": {
        "en": "Too many orders are already waiting for your family. I did not keep this one. "
        "Please ask again later.",
        "kn": "ನಿಮ್ಮ ಮನೆಯವರಿಗಾಗಿ ಈಗಾಗಲೇ ತುಂಬಾ ಆರ್ಡರ್‌ಗಳು ಕಾಯುತ್ತಿವೆ. ಇದನ್ನು ಇಟ್ಟುಕೊಂಡಿಲ್ಲ. ದಯವಿಟ್ಟು ನಂತರ ಮತ್ತೆ ಕೇಳಿ.",
    },
    "needs_review": {
        "en": "An earlier order has to be checked by your family first, so I cannot start a new "
        "one.",
        "kn": "ಹಿಂದಿನ ಆರ್ಡರ್ ಅನ್ನು ಮೊದಲು ನಿಮ್ಮ ಮನೆಯವರು ಪರಿಶೀಲಿಸಬೇಕು, ಆದ್ದರಿಂದ ಹೊಸದನ್ನು ಮಾಡಲು ಆಗುವುದಿಲ್ಲ.",
    },
    "not_found": {
        "en": "I could not find those items. Please tell me the items again.",
        "kn": "ಆ ವಸ್ತುಗಳು ಸಿಗಲಿಲ್ಲ. ದಯವಿಟ್ಟು ವಸ್ತುಗಳನ್ನು ಮತ್ತೆ ಹೇಳಿ.",
    },
    "store_error": {
        "en": "The store did not answer properly, so nothing was ordered. Please try again in a "
        "few minutes.",
        "kn": "ಅಂಗಡಿಯಿಂದ ಸರಿಯಾದ ಉತ್ತರ ಬರಲಿಲ್ಲ, ಆದ್ದರಿಂದ ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ. ಕೆಲವು ನಿಮಿಷಗಳ ನಂತರ ಮತ್ತೆ ಪ್ರಯತ್ನಿಸಿ.",
    },
    "not_available": {
        "en": "Some of these items are not available right now, so I did not order anything. "
        "Please ask again, or ask for something else.",
        "kn": "ಈ ಕೆಲವು ವಸ್ತುಗಳು ಈಗ ಲಭ್ಯವಿಲ್ಲ, ಆದ್ದರಿಂದ ಏನನ್ನೂ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ. ದಯವಿಟ್ಟು ಮತ್ತೆ ಕೇಳಿ, ಅಥವಾ ಬೇರೆ ವಸ್ತು ಕೇಳಿ.",
    },
    "below_minimum": {
        "en": "This order is below the store's minimum order value, so I did not order it. "
        "Please add a few more items.",
        "kn": "ಈ ಆರ್ಡರ್ ಅಂಗಡಿಯ ಕನಿಷ್ಠ ಆರ್ಡರ್ ಮೊತ್ತಕ್ಕಿಂತ ಕಡಿಮೆ ಇದೆ, ಆದ್ದರಿಂದ ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ. "
        "ದಯವಿಟ್ಟು ಇನ್ನೂ ಕೆಲವು ವಸ್ತುಗಳನ್ನು ಸೇರಿಸಿ.",
    },
    "order_too_large": {
        "en": "This order has too many items to show in one message, so I did not order it. "
        "Please order fewer items at a time.",
        "kn": "ಈ ಆರ್ಡರ್‌ನಲ್ಲಿ ತುಂಬಾ ವಸ್ತುಗಳಿವೆ, ಒಂದು ಸಂದೇಶದಲ್ಲಿ ತೋರಿಸಲು ಆಗುವುದಿಲ್ಲ, ಆದ್ದರಿಂದ "
        "ಆರ್ಡರ್ ಮಾಡಿಲ್ಲ. ದಯವಿಟ್ಟು ಒಮ್ಮೆಗೆ ಕಡಿಮೆ ವಸ್ತುಗಳನ್ನು ಹೇಳಿ.",
    },
}


def pick(table: dict[str, str], lang: str) -> str:
    return table.get(lang) or table["en"]


def prepare_failed(code: str | None, lang: str) -> str:
    """Fixed text for a prepare_order error code. An unknown code gets the generic retry text."""
    table = PREPARE_FAILED.get(code or "")
    return pick(table if table is not None else TRY_AGAIN, lang)
