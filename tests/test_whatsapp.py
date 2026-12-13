"""WhatsApp: every message is approved by the user, whatever the mode, and never sent from an unattended job."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from assistant import whatsapp  # noqa: E402
from assistant.agent import Agent  # noqa: E402
from assistant.tools import Toolbox, always_ask, needs_confirmation  # noqa: E402

SEND = {"action": "send", "to": "Mom", "text": "hi"}


def test_only_sending_asks():
    assert always_ask("whatsapp", SEND) and needs_confirmation("whatsapp", SEND)
    assert not needs_confirmation("whatsapp", {"action": "chats"}) and not always_ask("run_shell", {})


def test_auto_mode_and_always_do_not_skip_the_question(monkeypatch):
    from assistant.tui import Jarvis
    ui = Jarvis.__new__(Jarvis)
    ui.mode, ui.always = "auto", {"whatsapp"}
    assert not ui.auto_runs("whatsapp", SEND) and ui.auto_runs("whatsapp", {"action": "read", "chat": "Mom"})


def test_an_unattended_agent_never_sends(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(whatsapp, "run", lambda *a: sent.append(a) or "Sent")
    replies = iter([{"role": "assistant", "content": "", "tool_calls": [{"id": "1", "type": "function", "function": {
        "name": "whatsapp", "arguments": '{"action": "send", "to": "Mom", "text": "hi"}'}}]},
                    {"role": "assistant", "content": "ok"}])

    class LLM:
        def chat(self, messages, tools=None, on_token=None, **kw):
            return next(replies), {"tokens": 1, "tokens_per_sec": 1.0, "time_to_first_token": 0.0}

    agent = Agent(LLM(), Toolbox(tmp_path), confirm=None)
    agent.run("text mom hi")
    assert not sent and any("nobody is asking them" in str(m.get("content")) for m in agent.messages)


def test_chat_rows_and_names():
    assert whatsapp.format_chat_row(["Me", "(You)", "3:24 am", "pull columbina?"]) == "Me (You) (3:24 am): pull columbina?"
    assert whatsapp.format_chat_row(["IIITH", "12:35 am", "186 unread messages", "Mess Buy Sell", "186", "~Harith", ":",
                                     "SELL cycle"]) == "IIITH (12:35 am): Mess Buy Sell ~Harith SELL cycle  [186 unread]"
    assert whatsapp.same_name("‪me  ", "Me") and not whatsapp.same_name("Mom's friend", "Mom")
    assert whatsapp.phone_number("9000000002") == "919000000002" and whatsapp.phone_number("+1 415 555 0100") == "14155550100"
    assert whatsapp.phone_number("devansh cnd") is None


def test_files_by_folder_or_pattern(tmp_path, monkeypatch):
    from assistant import desktop
    monkeypatch.setattr(desktop, "known_folder", lambda name: tmp_path / "Downloads" if name == "downloads" else None)
    (tmp_path / "Downloads" / "cte").mkdir(parents=True)
    for n in ("b.pdf", "a.pdf", "notes.txt"):
        (tmp_path / "Downloads" / "cte" / n).write_text("x")
    assert [p.name for p in whatsapp.resolve_files(["Downloads/cte/*.pdf"])] == ["a.pdf", "b.pdf"]
    assert len(whatsapp.resolve_files("Downloads\\cte")) == 3
    card = whatsapp.describe_send({"to": "9000000002", "files": ["Downloads/cte/*.pdf"], "text": "lectures"})
    assert card == "to: 9000000002\nfiles (2):\n  a.pdf\n  b.pdf\n\nlectures"
    assert whatsapp.run("send", to="x", files=["Downloads/none/*.pdf"]).startswith("Error: no files found")


def test_a_phone_request_is_approved_with_a_yes_task_made_after_the_question(monkeypatch, tmp_path):
    from assistant import gtasks, tasks
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    board = [{"id": "old", "title": 'jarvis "yes"', "updated": "2026-10-25T01:00:00Z"}]   # an old yes does not count
    done = []

    def call(method, path, **kw):
        if method == "POST":
            return {"id": "ask", "updated": "2026-10-25T03:00:00Z"}
        if method == "PATCH":
            done.append(path.rsplit("/", 1)[1])
            return {}
        return {"items": list(board)}

    monkeypatch.setattr(gtasks, "client", lambda key: call)
    polls = []

    def sleep(s):
        polls.append(s)
        if len(polls) == 2:
            board.append({"id": "new", "title": 'Jarvis "Yes!"', "updated": "2026-10-25T03:02:00Z"})

    assert gtasks.ask_approval(None, "send", "to: x", sleep=sleep) and done == ["new", "ask"]
    board[:] = [{"id": "n2", "title": 'jarvis "no"', "updated": "2026-10-25T03:05:00Z"}]
    assert not gtasks.ask_approval(None, "send", "to: x", sleep=lambda s: None)
    assert not gtasks.ask_approval(None, "send", "to: x", wait=0, sleep=lambda s: None)       # no answer: no
    assert gtasks.REPLY_RE.match("yes") and not gtasks.REPLY_RE.match("yes send the pdfs to mom")

    monkeypatch.setattr(gtasks, "ask_approval", lambda *a, **k: True)
    confirm = tasks.phone_confirm(lambda n, a: False, lambda m: None)
    assert confirm("whatsapp", {"action": "send", "to": "x", "text": "hi"}) and not confirm("run_shell", {})


def test_a_folder_path_starting_with_a_known_folder(tmp_path, monkeypatch):
    from assistant import desktop
    (tmp_path / "cte").mkdir()
    (tmp_path / "cte" / "l1.pdf").write_text("x")
    monkeypatch.setattr(desktop, "known_folder", lambda name: tmp_path if name == "downloads" else None)
    assert desktop.resolve_folder("downloads/cte") == tmp_path / "cte" and desktop.resolve_folder("downloads/nope") is None
    assert [p.name for p in whatsapp.resolve_files(["downloads/cte/*.pdf"])] == ["l1.pdf"]


def test_reading_a_user_folder_by_a_relative_name(tmp_path, monkeypatch):
    from assistant import desktop
    home = tmp_path / "dl"
    (home / "cte").mkdir(parents=True)
    (home / "cte" / "l1.pdf").write_text("x")
    monkeypatch.setattr(desktop, "known_folder", lambda name: home if name == "downloads" else None)
    box = Toolbox(tmp_path / "ws")
    assert "l1.pdf" in box.list_dir("downloads/cte") and box.read_file("downloads/cte/l1.pdf").endswith("x")
    assert box._resolve("downloads/new.txt") == tmp_path / "ws" / "downloads" / "new.txt"     # writes stay in the workspace


def test_a_folder_lists_its_own_entries_before_its_subfolders(tmp_path):
    for i in range(150):
        (tmp_path / "acn" / f"d{i}").mkdir(parents=True)
    (tmp_path / "cte").mkdir()
    out = Toolbox(tmp_path).list_dir(".")
    assert "cte/" in out.split("inside the subfolders")[0]


def test_a_shell_path_missed_in_the_jarvis_folder_names_the_real_one(tmp_path, monkeypatch):
    from assistant import desktop
    dl = tmp_path / "dl"
    (dl / "cte").mkdir(parents=True)
    monkeypatch.setattr(desktop, "known_folder", lambda name: dl if name == "downloads" else None)
    box = Toolbox(tmp_path / "ws")
    err = f"Get-ChildItem : Cannot find path '{tmp_path / 'ws' / 'downloads' / 'cte'}' because it does not exist."
    assert f"The folder you mean is {dl / 'cte'}" in box._add_hints(err, "run_shell")


def test_the_whatsapp_recipe_comes_with_file_sending_requests():
    from assistant import skills
    names = lambda text: [s.name for s in skills.match(text, skills.load_skills())]
    assert "whatsapp" in names("open my downloads folder then there is a folder named cte , from it send 2 pdf to ravi 9000000001")
    assert "whatsapp" in names("send hii to devansh on whatsapp") and "whatsapp" not in names("find internships and save in excel")


def test_count_sends_only_that_many(tmp_path, monkeypatch):
    for n in ("a.pdf", "b.pdf", "c.pdf"):
        (tmp_path / n).write_text("x")
    card = whatsapp.describe_send({"to": "9000000001", "files": [str(tmp_path / "*.pdf")], "count": 2})
    assert card == "to: 9000000001\nfiles (2):\n  a.pdf\n  b.pdf"
    sent = []
    monkeypatch.setattr(whatsapp, "session", lambda fn: sent.append(fn) or "ok")
    monkeypatch.setattr(whatsapp, "send", lambda page, to, text, paths: [p.name for p in paths])
    whatsapp.run("send", to="9000000001", files=[str(tmp_path / "*.pdf")], count=2)
    assert sent[0](None) == ["a.pdf", "b.pdf"]


def test_after_a_no_the_same_job_does_not_ask_again(monkeypatch):
    from assistant import gtasks, tasks
    asked = []
    monkeypatch.setattr(gtasks, "ask_approval", lambda *a, **k: asked.append(a) and False)
    confirm = tasks.phone_confirm(None, lambda m: None)
    send = {"action": "send", "to": "9000000001", "text": "hi"}
    assert not confirm("whatsapp", send) and not confirm("whatsapp", send) and len(asked) == 1


def test_a_message_counts_as_sent_only_when_whatsapp_says_so():
    assert whatsapp.message_status([]) == "pending"
    assert whatsapp.message_status(["You:| Pending "]) == "pending"            # uploading: closing now would kill it
    assert whatsapp.message_status([" Read |Forward media"]) == "sent"
    assert whatsapp.message_status(["You:| Delivered "]) == "sent"
    assert whatsapp.message_status(["Something went wrong. Click to learn more.|You:"]) == "failed"


def test_questions_about_earlier_work_get_the_jobs_recipe_not_the_pdf_one():
    from assistant import skills
    names = lambda text: [s.name for s in skills.match(text, skills.load_skills())]
    assert names("u did not send the pdf in the last job ?") == ["jobs"]
    assert names("open downloads, folder cte, send 2 pdf to ravi 9000000001") == ["whatsapp"]
    assert names("make a pdf invoice for 3 pens") == ["pdf"]


def test_minus_one_is_the_job_before_the_question(tmp_path, monkeypatch):
    from assistant import tasks
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    old = tasks.add("send 2 pdfs to ravi")
    old["status"] = "done"
    tasks.save(old)
    asking = tasks.add("u did not send the pdf in the last job ?")
    asking["status"] = "running"
    tasks.save(asking)
    assert "send 2 pdfs to ravi" in tasks.describe(-1) and "No job" in tasks.describe(9)


def test_send_to_phone_finds_a_file_by_a_user_folder_name(tmp_path, monkeypatch):
    from assistant import desktop, wa_inbox
    home = tmp_path / "dl"
    (home / "cte").mkdir(parents=True)
    (home / "cte" / "Ada Guide.pdf").write_text("x")
    monkeypatch.setattr(desktop, "known_folder", lambda name: home if name == "downloads" else None)
    sent = []
    monkeypatch.setattr(wa_inbox, "queue_message", lambda note, files: sent.extend(files))
    assert Toolbox(tmp_path / "ws").send_to_phone("downloads/cte/Ada Guide.pdf").startswith("Queued")
    assert sent == [(home / "cte" / "Ada Guide.pdf").resolve()]


def test_send_to_phone_sends_every_pdf_matching_a_pattern(tmp_path, monkeypatch):
    from assistant import desktop, wa_inbox
    home = tmp_path / "dl"
    (home / "bullet").mkdir(parents=True)
    for n in ("a.pdf", "b.pdf", "notes.txt"):
        (home / "bullet" / n).write_text("x")
    monkeypatch.setattr(desktop, "known_folder", lambda name: home if name == "downloads" else None)
    sent = []
    monkeypatch.setattr(wa_inbox, "queue_message", lambda note, files: sent.extend(files))
    out = Toolbox(tmp_path / "ws").send_to_phone("downloads/bullet/*.pdf")
    assert [f.name for f in sent] == ["a.pdf", "b.pdf"] and "a.pdf, b.pdf" in out


def test_whatsapp_to_my_own_number_needs_no_yes_but_anyone_else_does(monkeypatch):
    from assistant import tools
    monkeypatch.setattr(tools, "lookup_key", lambda k: "+91 90000 00001" if k == "WHATSAPP_NUMBER" else None)
    send = lambda to: tools.always_ask("whatsapp", {"action": "send", "to": to, "text": "hi"})
    assert not send("9000000001") and not send("+919000000001")
    assert send("9000000002") and send("mom") and send("")
