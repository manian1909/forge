"""Code fixes for the forge3 stress run (2026-11-22)."""
from assistant.agent import DESKTOP_RE, LINKS_ASK_RE, cut_bot_tail, fix_call


def test_sign_off_with_emoji_is_cut():
    assert cut_bot_tail("I sent the email. Let me know if you need anything else! \U0001F60A") == "I sent the email."
    assert cut_bot_tail("Opened it. Hope that's what you needed!") == "Opened it."


def test_app_opened_as_folder_becomes_open_app():
    assert fix_call("open_folder", {"path": "downloads/cte"}, "i need excel open") == ("open_app", {"name": "excel"})
    assert fix_call("open_folder", {"path": "explorer"}, "open file explorer") == ("open_app", {"name": "file explorer"})
    assert fix_call("open_folder", {"path": "x"}, "open my excel folder")[0] == "open_folder"


def test_bare_folder_name_opens_the_folder():
    assert fix_call("open_app", {"name": "Spotify"}, "open music") == ("open_folder", {"path": "music"})
    assert fix_call("open_app", {"name": "Spotify"}, "open spotify") == ("open_app", {"name": "Spotify"})


def test_whatsapp_person_is_read_not_listed():
    assert fix_call("whatsapp", {"action": "chats"}, "read my whatsapp chat with Papa") == ("whatsapp", {"action": "read", "chat": "Papa"})
    assert fix_call("whatsapp", {"action": "chats"}, "list my recent whatsapp chats") == ("whatsapp", {"action": "chats"})


def test_play_phrasings_are_desktop_orders():
    for t in ("put believer on, i need a mood lift", "can you put on blinding lights for me", "i wanna hear kesariya"):
        assert DESKTOP_RE.search(t)


def test_link_requests_are_left_alone():
    assert LINKS_ASK_RE.search("find me links for cheap laptops")
    assert not LINKS_ASK_RE.search("search the web: what is the price of the Halden 3 smartwatch?")
