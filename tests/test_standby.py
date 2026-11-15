"""Jarvis steps aside when other programs need the memory, and background tasks survive pauses, crashes and restarts."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from assistant import tasks  # noqa: E402
from assistant.agent import Agent  # noqa: E402
from assistant.governor import GovernedLLM, Governor  # noqa: E402
from assistant.tools import Toolbox  # noqa: E402

PAGE = "Stipend: 60,000 70,000 80,000 1,10,000 per month, or 12 LPA. Open to the 2027 and 2028 batch. " * 5


@pytest.fixture(autouse=True)
def posting_pages(monkeypatch):
    """Rows are checked against their linked page; tests get this page instead of the network."""
    monkeypatch.setattr(tasks, "fetch_page", lambda url: PAGE)


STATS = {"tokens": 1, "tokens_per_sec": 1.0, "time_to_first_token": 0.0}
FREE, GAME = (8000, set(), False), (8000, {"game.exe"}, False)


def probe(*states):
    """Readings in order; the last one repeats."""
    left = list(states)
    return lambda: left.pop(0) if len(left) > 1 else left[0]


def governor(*states, **kw):
    return Governor("http://x/v1", "forge", heavy=["game"], settle=0, check_every=0, probe=probe(*states),
                    sleep=lambda s: None, **kw)


def test_reasons_to_pause():
    g = governor(FREE)
    assert g.busy_reason() is None
    g.probe = probe((900, set(), False))
    assert "0.9 GB" in g.busy_reason()
    g.probe = probe((8000, {"game.exe", "chrome.exe"}, False))
    assert g.busy_reason() == "game.exe is running"
    g.probe = probe((8000, set(), True))
    assert g.busy_reason() == "a full-screen app is open"
    g.probe = probe((3000, set(), False))                 # enough to keep going, not enough to load the model again
    assert g.busy_reason() is None and g.busy_reason(need_mb=4800)


def test_a_game_not_on_the_list_is_noticed_by_its_gpu_use():
    g = governor((8000, set(), False, {"chrome.exe": 40}),          # one burst (a video starting) is not enough
                 (8000, set(), False, {"chrome.exe": 3, "game2.exe": 70}),
                 (8000, set(), False, {"game2.exe": 65}),
                 (8000, set(), False, {}))
    assert g.busy_reason() is None and g.busy_reason() is None
    assert g.busy_reason() == "game2.exe is using the GPU (65%)"
    assert g.busy_reason() is None                                    # closed


def test_pmon_rows_are_read_by_program():
    text = ("# gpu         pid   type     sm    mem    enc    dec    jpg    ofa    command\n"
            "# Idx           #    C/G      %      %      %      %      %      %    name\n"
            "    0       9072   C+G      -      -      -      -      -      -    msedgewebview2.e\n"
            "    0      23128   C+G     21      4      -      -      -      -    python.exe\n"
            "    0      31337   C+G     88     40      -      -      -      -    GenshinImpact.e\n"
            "    0        555   C       50     10      -      -      -      -    ollama.exe\n")
    names = {23128: "python.exe", 31337: "genshinimpact.exe", 555: "ollama.exe"}
    from assistant.governor import parse_pmon
    assert parse_pmon(text, {"ollama.exe"}, names.get) == {"python.exe": 21, "genshinimpact.exe": 88}


def test_pausing_again_right_after_resuming_waits_longer_each_time():
    clock = {"t": 1000.0}
    import assistant.governor as gov
    real_time = gov.time.time
    gov.time.time = lambda: clock["t"]
    try:
        g = Governor("http://x/v1", "forge", settle=30, probe=lambda: (8000, set(), False),
                     sleep=lambda s: clock.__setitem__("t", clock["t"] + s))
        waits = [g.wait_for_room("low RAM") for _ in range(3)]          # three pauses back to back
        clock["t"] += 600
        waits.append(g.wait_for_room("low RAM"))                         # a pause long after the last resume
    finally:
        gov.time.time = real_time
    assert waits == [30, 60, 120, 30]


class Streamy:
    """A client that streams two pieces and checks the governor between them, like LLMClient does."""
    model = "forge"

    def __init__(self):
        self.on_chunk, self.calls = None, 0

    def chat(self, messages, tools=None, on_token=None, deadline=None):
        self.calls += 1
        for piece in ("Hel", "lo"):
            self.on_chunk()
            if on_token:
                on_token(piece)
        return {"role": "assistant", "content": "Hello"}, dict(STATS)


def test_a_game_starting_mid_reply_pauses_then_the_reply_is_written_again():
    # free when the reply starts, the game starts during it, it is still running once, then it closes
    g = governor(FREE, FREE, GAME, GAME, FREE)
    inner, paused = Streamy(), []
    llm = GovernedLLM(inner, g, on_pause=paused.append)
    msg, _ = llm.chat([{"role": "user", "content": "hi"}])
    assert msg["content"] == "Hello" and inner.calls == 2
    assert paused == ["game.exe is running"] and g.pauses == 1


def test_nothing_starts_while_the_machine_is_busy():
    g = governor(GAME, GAME, GAME, FREE)
    inner = Streamy()
    GovernedLLM(inner, g).chat([{"role": "user", "content": "hi"}])
    assert inner.calls == 1 and g.pauses == 1


class Script:
    def __init__(self, *replies):
        self.replies, self.seen = list(replies), []

    def chat(self, messages, tools=None, on_token=None, deadline=None):
        self.seen.append([dict(m) for m in messages])
        r = self.replies.pop(0)
        if isinstance(r, BaseException):
            raise r
        return r, dict(STATS)


def say(text):
    return {"role": "assistant", "content": text}


def call(name, cid="c1", **args):
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


def test_resume_carries_on_after_the_last_finished_step():
    saved = []
    a = Agent(Script(call("list_dir", path="."), RuntimeError("process killed")), Toolbox(tempfile.mkdtemp()), confirm=None)
    a.journal = lambda m: saved.append([dict(x) for x in m])
    with pytest.raises(RuntimeError):
        a.run("list the folder")
    last = saved[-1]
    assert [m["role"] for m in last] == ["system", "user", "assistant", "tool"]
    llm = Script(say("The folder is empty."))
    out, _ = Agent(llm, Toolbox(tempfile.mkdtemp()), confirm=None).resume("list the folder", last)
    assert out == "The folder is empty." and llm.seen[0][-1]["role"] == "tool"     # not asked to start over


def test_a_tool_call_without_its_result_is_asked_for_again_not_run_blind():
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "go"}, call("list_dir", path=".")]
    llm = Script(say("ok"))
    Agent(llm, Toolbox(tempfile.mkdtemp()), confirm=None).resume("go", msgs)
    assert llm.seen[0][-1]["role"] == "user" and llm.seen[0][-1]["content"].startswith("go\n\n(system note)")   # the request plus the voice reminder


def make_agents(*scripts):
    left = list(scripts)
    return lambda: Agent(left.pop(0), Toolbox(tempfile.mkdtemp()), confirm=None, verify_code=False)


def test_a_task_survives_the_worker_being_killed_and_finishes_on_the_next_start(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    t = tasks.add("list the folder")
    first = Script(call("list_dir", path="."), KeyboardInterrupt())          # the worker is stopped after one step
    second = Script(say("Nothing in it."))
    with pytest.raises(KeyboardInterrupt):
        tasks.work(make_agents(first), None, lambda m: None, sleep=lambda s: None)
    on_disk = tasks.load(t["id"])
    assert on_disk["status"] == "running" and on_disk["messages"][-1]["role"] == "tool"
    assert tasks.worker_pid() is None                                        # the lock was released
    done = tasks.work(make_agents(second), None, lambda m: None, results_dir=tmp_path / "results", once=True,
                      sleep=lambda s: None)
    assert done[0]["status"] == "done" and done[0]["answer"] == "Nothing in it."
    assert second.seen[0][-1]["role"] == "tool"                              # resumed, not restarted
    assert "Nothing in it." in Path(done[0]["result_file"]).read_text(encoding="utf-8")


def test_server_errors_are_retried_from_the_saved_step(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    tasks.add("list the folder")
    waits = []
    done = tasks.work(make_agents(Script(call("list_dir", path="."), ConnectionError("ollama restarted")), Script(say("Empty."))),
                      None, lambda m: None, once=True, sleep=waits.append)
    assert done[0]["status"] == "done" and waits == [30]


def test_cancelled_tasks_stop_at_the_next_step(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    t = tasks.add("loop forever")

    class Canceller(Script):
        def chat(self, messages, **kw):
            tasks.cancel(t["id"])
            return call("list_dir", path="."), dict(STATS)

    done = tasks.work(make_agents(Canceller()), None, lambda m: None, once=True, sleep=lambda s: None)
    assert done[0]["status"] == "cancelled" and tasks.next_task() is None


def test_only_one_worker_at_a_time(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    assert tasks.pid_alive(os.getpid()) and not tasks.pid_alive(0)
    assert tasks.claim_worker() and tasks.worker_pid() == os.getpid()
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        (tmp_path / "tasks" / "worker.lock").write_text(str(other.pid))      # some other live process holds it
        said = []
        assert tasks.work(make_agents(), None, said.append, once=True) == [] and "already running" in said[0]
    finally:
        other.kill()


def test_regular_task_files_each_item_and_forgets_the_conversation(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    task = tasks.add("find cool github projects", regular=True)
    seen_prompts, made = [], []

    class FakeAgent:
        def __init__(self):
            self.messages, self.llm = [], object()

        def run(self, prompt, **kw):
            assert prompt == "find cool github projects"           # the user's words alone; the round note is a hint
            prompt = f"{prompt}\n\n{kw['hints']}"
            seen_prompts.append(prompt)
            n = len(seen_prompts)
            page = "x" * 900 if n != 2 else "Error: blocked"        # item 2 fails: no real page came back
            self.messages = [{"role": "user", "content": prompt}] * 50 + [
                {"role": "assistant", "content": "", "tool_calls": [{"id": "c", "function": {"name": "fetch_url"}}]},
                {"role": "tool", "tool_call_id": "c", "content": page}]
            if n == 5:
                tasks.cancel(task["id"])
            return f"ITEM: project{n}\n" + "features " * 60, []

        def resume(self, prompt, messages, **kw):                 # the nudge does not help for item 2
            self.messages = messages
            return "ITEM: project2\nthin", []

    done = tasks.run_one(task, lambda: made.append(1) or FakeAgent(), None, lambda m: None,
                         results_dir=tmp_path / "results", sleep=lambda s: None)
    assert done["status"] == "cancelled" and done["items"] == ["project1", "project3", "project4"]   # 2 skipped, 5 cancelled
    assert "project1" in seen_prompts[2] and "project3" not in seen_prompts[2]      # earlier names, not the chat
    assert "do not retry: project2" in seen_prompts[2]
    assert done["messages"] == []                                                   # nothing carried over
    notes = Path(done["result_file"]).read_text(encoding="utf-8")
    assert "## 1. project1" in notes and "features features" in notes and "project2" not in notes


def test_regular_task_with_excel_in_the_prompt_adds_a_row_per_item(tmp_path):
    from openpyxl import load_workbook
    task = {"id": "t1", "prompt": "find internships and save them in an excel", "items": []}
    for n in (1, 2):
        tasks.add_item(task, f"ITEM: Acme {n}\n- Company: Acme {n}\nRole: SDE intern\nStipend: 60000/month\nLink: https://x/{n}", tmp_path)
    ws = load_workbook(next(tmp_path.glob("*.xlsx"))).active
    assert [c.value for c in ws[1]] == ["Company", "Role", "Stipend", "Link"]
    assert [c.value for c in ws[3]] == ["Acme 2", "SDE intern", "60000/month", "https://x/2"] and ws.max_row == 3


def test_a_round_that_only_searched_is_sent_back_to_open_a_page(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    task = tasks.add("find internships", regular=True)
    search = [{"role": "assistant", "content": "", "tool_calls": [{"id": "c", "function": {"name": "web_search"}}]},
              {"role": "tool", "tool_call_id": "c", "content": "links " * 300}]
    fetch = [{"role": "assistant", "content": "", "tool_calls": [{"id": "c", "function": {"name": "fetch_url"}}]},
             {"role": "tool", "tool_call_id": "c", "content": "page " * 300}]
    calls = []

    class FakeAgent:
        llm = object()
        messages = []

        def run(self, prompt, **kw):
            calls.append("run")
            if calls.count("run") > 1:                              # second round: stop the test
                tasks.cancel(task["id"])
            self.messages = search
            return "Okay, I looked around.", []

        def resume(self, prompt, messages, **kw):
            calls.append("resume")
            assert "fetch_url" in messages[-1]["content"]          # the nudge is the last message
            self.messages = messages + fetch
            return "ITEM: Acme\n" + "details " * 80, []

    done = tasks.run_one(task, FakeAgent, None, lambda m: None, results_dir=tmp_path / "r", sleep=lambda s: None)
    assert calls == ["run", "resume", "run"] and done["items"] == ["Acme"] and done["bad_turns"] == 0


def test_only_the_first_item_is_filed_and_markdown_is_stripped(tmp_path):
    from openpyxl import load_workbook
    task = {"id": "t2", "prompt": "list jobs in a spreadsheet", "items": []}
    reply = "ITEM: Acme\n- **Company:** Acme\n- **Pay:** 60k\n\nITEM: Other\n- **Company:** Other\n- **Pay:** 1k"
    tasks.add_item(task, reply, tmp_path)
    ws = load_workbook(next(tmp_path.glob("*.xlsx"))).active
    assert task["items"] == ["Acme"] and ws.max_row == 2
    assert [c.value for c in ws[2]] == ["Acme", "60k"] and "Other" not in next(tmp_path.glob("*.md")).read_text()


def test_a_chatty_answer_after_opening_a_page_is_asked_again_in_the_right_form(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    task = tasks.add("find jobs", regular=True)
    fetch = [{"role": "assistant", "content": "", "tool_calls": [{"id": "c", "function": {"name": "fetch_url"}}]},
             {"role": "tool", "tool_call_id": "c", "content": "page " * 300}]
    calls = []

    class FakeAgent:
        llm = object()
        messages = []

        def run(self, prompt, **kw):
            calls.append("run")
            if calls.count("run") > 1:
                tasks.cancel(task["id"])
            self.messages = fetch
            return "Okay, I see you want jobs. Here is what I found in general terms.", []

        def resume(self, prompt, messages, **kw):
            calls.append("resume")
            assert messages[-1]["content"] == tasks.NUDGE_FORMAT
            self.messages = messages
            return "ITEM: Acme\n" + "details " * 80, []

    done = tasks.run_one(task, FakeAgent, None, lambda m: None, results_dir=tmp_path / "r", sleep=lambda s: None)
    assert calls[:2] == ["run", "resume"] and done["items"] == ["Acme"]


def test_label_value_pairs_become_columns(tmp_path):
    from openpyxl import load_workbook
    task = {"id": "t3", "prompt": "jobs into excel", "items": []}
    tasks.add_item(task, "ITEM: Acme\nLabel: Pay  \nValue: 60k\nLabel: City\nValue: Pune", tmp_path)
    ws = load_workbook(next(tmp_path.glob("*.xlsx"))).active
    assert [c.value for c in ws[1]] == ["Pay", "City"] and [c.value for c in ws[2]] == ["60k", "Pune"]


def test_requested_fields_are_read_from_the_task_and_checked():
    assert tasks.requested_fields("Find jobs. Give these details as lines: Company, Role, Pay and Link. Skip junk.") == \
        ["Company", "Role", "Pay", "Link"]
    assert tasks.requested_fields("Find popular repos and summarize them") == []
    page = [{"role": "assistant", "content": "", "tool_calls": [{"id": "c", "function": {"name": "fetch_url"}}]},
            {"role": "tool", "tool_call_id": "c", "content": "page " * 300}]
    fields = ["Company", "Role", "Pay", "Link"]
    other = "ITEM: Acme\nBatch: 2028\nQualification: BE\nSalary: 1\n" + "x" * 400
    mine = "ITEM: Acme\nCompany: Acme\nRole: SDE\nPay: 60k\nLink: u\n" + "x" * 400
    assert tasks.good_item(other, page, fields)[2] == "missing the requested fields"
    assert tasks.good_item(mine, page, fields)[0]


def test_bold_label_with_colon_outside_is_read_and_unreadable_answers_fail():
    assert tasks.parse_row("ITEM: A\n- **Company**: CGI\n- **Stipend**: 60k\n- Link: [x](http://y)") == \
        {"Company": "CGI", "Stipend": "60k", "Link": "http://y"}
    page = [{"role": "assistant", "content": "", "tool_calls": [{"id": "c", "function": {"name": "fetch_url"}}]},
            {"role": "tool", "tool_call_id": "c", "content": "page " * 300}]
    prose = "ITEM: A\n" + "this is a long paragraph without any fields in it " * 12
    assert tasks.good_item(prose, page, sheet=True)[2].startswith("no 'field: value'")
    assert tasks.good_item(prose, page, sheet=False)[0]


def test_a_short_row_is_enough_for_a_sheet_but_not_for_notes():
    page = [{"role": "assistant", "content": "", "tool_calls": [{"id": "c", "function": {"name": "fetch_url"}}]},
            {"role": "tool", "tool_call_id": "c", "content": "page " * 300}]
    row = "ITEM: A\nCompany: A\nPay: 60k\nLink: u"
    assert tasks.good_item(row, page, sheet=True)[0]
    assert tasks.good_item(row, page, sheet=False)[2].startswith("answer too short")


def test_each_job_gets_a_plain_log_file_naming_the_sites_it_touches(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    task = tasks.add("read a page")

    class FakeAgent:
        llm = object()
        messages = []

        def run(self, prompt, on_tool=None, on_result=None, **kw):
            on_tool("fetch_url", {"url": "https://example.com/job/1"})
            on_result("fetch_url", "Company   Acme\nStipend 60k")
            return "done", []

    done = tasks.run_one(task, FakeAgent, None, lambda m: None, results_dir=tmp_path / "r", sleep=lambda s: None)
    text = Path(done["log_file"]).read_text(encoding="utf-8")
    assert "fetch_url: https://example.com/job/1" in text and "-> 26 chars: Company Acme Stipend 60k" in text


def test_a_worker_started_before_the_code_changed_is_replaced(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    killed, started = [], []
    monkeypatch.setattr(tasks, "worker_pid", lambda: 4242)
    monkeypatch.setattr(tasks, "stop_worker", lambda pid: killed.append(pid))

    class P:
        pid = 5151

    monkeypatch.setattr(tasks.subprocess, "Popen", lambda *a, **k: started.append(1) or P())
    assert tasks.start_worker() == 5151 and killed == [4242]            # no stamp file: an old worker
    monkeypatch.setattr(tasks, "worker_pid", lambda: 5151)
    assert tasks.start_worker() == 5151 and killed == [4242] and len(started) == 1   # stamp matches: left alone


def test_the_lock_screen_is_not_a_full_screen_app():
    from assistant import governor
    assert {"lockapp.exe", "logonui.exe"} <= governor.NOT_GAMES


def test_a_repeating_job_parks_itself_mid_item_when_a_request_waits(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    regular = tasks.add("loop forever", regular=True)
    tasks.add("quick question")

    class FakeAgent:
        llm = object()
        messages = []

        def run(self, prompt, **kw):
            self.journal([{"role": "user", "content": "partial work"}])      # the next model call is about to happen
            raise AssertionError("should have stepped aside")

    done = tasks.run_one(regular, FakeAgent, None, lambda m: None, results_dir=tmp_path / "r", sleep=lambda s: None)
    assert done["status"] == "queued" and done["messages"] == [{"role": "user", "content": "partial work"}]
    assert tasks.next_task()["prompt"] == "quick question"


def test_amounts_and_the_numbers_a_task_requires():
    assert [tasks.parse_amount(x) for x in ["₹50,000/month", "1.25 Lakhs/Month", "50K–67K", "Best in Industry"]] == \
        [50000, 125000, 50000, None]
    task = {"id": "t9", "prompt": "find jobs with stipend above ₹50,000 per month, save in excel", "items": []}
    row = lambda pay: f"ITEM: A\nCompany: A\nStipend: {pay}\nLink: http://a/1"
    assert "not above 50,000" in tasks.content_problem(task, row("₹50,000/month"), None)
    assert "not a figure" in tasks.content_problem(task, row("Best in Industry"), None)
    assert tasks.content_problem(task, row("₹60,000/month"), None) == ""
    assert tasks.content_problem({"id": "t8", "prompt": "list things in excel", "items": []}, row("Best in Industry"), None) == ""


def test_the_same_posting_is_not_added_to_the_sheet_twice(tmp_path):
    task = {"id": "t10", "prompt": "jobs into excel", "items": []}
    reply = "ITEM: CGI\nCompany: CGI\nRole: Apprentice\nLink: http://x/cgi"
    assert tasks.content_problem(task, reply, tmp_path) == ""
    tasks.add_item(task, reply, tmp_path)
    assert tasks.content_problem(task, reply.replace("CGI", "Cgi Group"), tmp_path).startswith("link is a listing page")   # another name, same link
    task["links"] = []                                      # a job from before links were remembered: the sheet itself catches it
    assert tasks.content_problem(task, reply, tmp_path) == "already in the sheet"
    assert tasks.content_problem(task, reply.replace("CGI", "Cgi Group"), tmp_path) == "already in the sheet"   # same link, new name
    assert tasks.content_problem(task, reply.replace("/cgi", "/other"), tmp_path) == ""


def test_a_rejected_item_is_sent_back_with_the_reason_and_the_same_task_shares_one_sheet(tmp_path, monkeypatch):
    from openpyxl import load_workbook
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    prompt = "Find internships with stipend above 50,000. Save in excel. Details as lines: Company, Stipend, Link"
    fetch = [{"role": "assistant", "content": "", "tool_calls": [{"id": "c", "function": {"name": "fetch_url"}}]},
             {"role": "tool", "tool_call_id": "c", "content": "page " * 300}]
    row = "ITEM: {0} Labs Intern\nCompany: {0}\nStipend: {1}\nLink: https://x/{0}"
    seen = []

    def fake(task, replies):
        class FakeAgent:
            llm = object()
            messages = []

            def run(self, prompt, **kw):
                self.messages = fetch
                if not replies:                      # the next round after the last reply: stop the job
                    tasks.cancel(task["id"])
                    return "(nothing)", []
                return replies.pop(0), []

            def resume(self, prompt, messages, **kw):
                seen.append(messages[-1]["content"])
                self.messages = messages
                return replies.pop(0), []
        return FakeAgent

    first = tasks.add(prompt, regular=True, harvest=False)    # this test is about the agent path
    tasks.run_one(first, fake(first, [row.format("Cgi", "Best in Industry"), row.format("Acme", "60,000")]),
                  None, lambda m: None, results_dir=tmp_path / "r", sleep=lambda s: None)
    assert "'Cgi Labs Intern' cannot be used: Stipend 'Best in Industry' is not a figure" in seen[0]
    second = tasks.add(prompt, regular=True, harvest=False)                 # same task again, a new job: same sheet, old names remembered
    second["skipped"], second["skip_why"] = ["Cgi Labs Intern"], {"Cgi Labs Intern": "no figure"}
    tasks.save(second)
    tasks.run_one(second, fake(second, [row.format("Cgi", "70,000"), row.format("Beta", "80,000")]),
                  None, lambda m: None, results_dir=tmp_path / "r", sleep=lambda s: None)
    assert "already filed or rejected earlier" in seen[1]
    sheets = list((tmp_path / "r").glob("*.xlsx"))
    assert len(sheets) == 1
    assert [r[0] for r in load_workbook(sheets[0]).active.iter_rows(min_row=2, values_only=True)] == ["Acme", "Beta"]
    assert "2 items filed" not in tasks.describe() and "repeating, 1 items filed" in tasks.describe()
    assert "items filed: 1 (Beta Labs Intern)" in tasks.describe(len(tasks.all_tasks()))


def test_search_retries_dropouts_flags_repeats_and_names_already_tried(monkeypatch, tmp_path):
    import ddgs
    calls = []

    class FakeDDGS:
        def text(self, query, max_results=5):
            calls.append(query)
            if len(calls) == 1:
                raise ddgs.exceptions.DDGSException("DNSError: error resolving DNS")
            return [{"title": "CGI Java AI Apprentice drive", "href": "https://x", "body": "stipend best in industry"}]

    monkeypatch.setattr(ddgs, "DDGS", FakeDDGS)
    monkeypatch.setattr("assistant.tools.time.sleep", lambda s: None)
    box = Toolbox(tmp_path)
    box.avoid = [("CGI Java AI Apprentice Off Campus Drive 2026", "stipend not a figure")]
    out = box.web_search("interns")
    assert len(calls) == 2 and out.startswith("[Already done or rejected") and "stipend not a figure" in out
    assert "already ran this exact search" in box.web_search("Interns ")


def test_a_yearly_figure_is_compared_per_month_and_the_required_year_must_be_listed(tmp_path):
    task = {"id": "t9", "items": [], "prompt": "Find internships for the 2028 batch with stipend above ₹50,000 per month. "
                                               "Save them in excel."}
    row = "ITEM: X\nCompany: X\nStipend: {}\nEligibility: {}\nLink: https://x/{}"
    assert tasks.content_problem(task, row.format("₹3.5 LPA – ₹7.0 LPA", "Any Batch", 1), tmp_path) == \
        "Stipend 29,167 is not above 50,000"
    assert "does not include 2028" in tasks.content_problem(task, row.format("₹1,10,000 / Month", "2025, 2026 Batch", 2), tmp_path)
    assert tasks.content_problem(task, row.format("₹1,10,000 / Month", "2027 and 2028 batch", 3), tmp_path) == ""
    assert tasks.content_problem(task, row.format("₹12 LPA", "BTech students", 4), tmp_path) == ""   # 1 lakh a month


def test_a_row_is_checked_against_its_own_link(monkeypatch, tmp_path):
    task = {"id": "t10", "items": [], "prompt": "Find internships for the 2028 batch with stipend above ₹50,000 per month. "
                                                "Give these details as lines: Company, Stipend, Link. Save them in excel."}
    row = "ITEM: X\nCompany: X\nStipend: {}\nLink: {}"
    assert tasks.content_problem(task, row.format("₹1,10,000 / Month", "[Apply](https://x/1)"), tmp_path) == ""
    assert "does not show the stipend" in tasks.content_problem(task, row.format("₹95,000 / Month", "https://x/2"), tmp_path)
    assert tasks.content_problem(task, row.format("₹1,10,000 / Month", "Apply online"), tmp_path).startswith("no web link")
    monkeypatch.setattr(tasks, "fetch_page", lambda url: "Stipend 1,10,000 a month, open to 2026 graduates. " * 9)
    assert tasks.content_problem(task, row.format("₹1,10,000 / Month", "https://x/3"), tmp_path) == "its link does not mention 2028"
    monkeypatch.setattr(tasks, "fetch_page", lambda url: "")
    assert "did not open" in tasks.content_problem(task, row.format("₹1,10,000 / Month", "https://x/4"), tmp_path)
    assert tasks.parse_row(row.format("1", "[Apply](https://x/5)"))["Link"] == "https://x/5"


def test_a_waiting_request_takes_over_from_a_paused_repeating_job(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    job = tasks.add("find jobs", regular=True)
    g = governor((8000, {"game.exe"}, False))         # paused for a game, for as long as the game runs

    class FakeAgent:
        messages = []

        def __init__(self):
            self.llm = GovernedLLM(type("L", (), {"chat": lambda *a, **k: ("x", [], STATS)})(), g)

        def run(self, prompt, **kw):
            tasks.add("say hi")                           # a request arrives while the job is paused
            self.llm.chat([])
            raise AssertionError("should have handed over")

    done = tasks.run_one(job, FakeAgent, None, lambda m: None, results_dir=tmp_path / "r", sleep=lambda s: None)
    assert done["status"] == "queued" and tasks.next_task()["prompt"] == "say hi"


def test_a_repeating_job_counts_its_candidates_and_remembers_a_rejected_name_once(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    task = tasks.add("Find internships with stipend above 50,000. Save in excel.", regular=True)
    fetch = [{"role": "assistant", "content": "", "tool_calls": [{"id": "c", "function": {"name": "fetch_url"}}]},
             {"role": "tool", "tool_call_id": "c", "content": "page " * 300}]
    row = "ITEM: {0} Labs Intern\nCompany: {0}\nStipend: {1}"
    replies = [row.format("Acme", "60,000"), row.format("Cgi", "40,000")]

    class FakeAgent:
        llm = object()
        messages = []

        def run(self, prompt, **kw):
            self.messages = fetch
            return replies.pop(0), []

        def resume(self, prompt, messages, **kw):          # asked again, it names the same item; the next ask ends the test
            self.messages = messages
            if len(messages) >= len(fetch) + 2:
                tasks.cancel(task["id"])
            return row.format("Cgi", "40,000"), []

    tasks.run_one(task, FakeAgent, None, lambda m: None, results_dir=tmp_path / "r", sleep=lambda s: None)
    done = tasks.load(task["id"])
    s = done["stats"]
    assert (s["candidates"], s["filed"], s["rounds"]) == (3, 1, 2)
    assert s["reasons"] == {"figure too low": 1, "repeat of an earlier one": 1}
    assert done["skipped"] == ["Cgi Labs Intern"] and s["active_s"] >= 0


def test_describe_prints_the_numbers_and_survives_nothing_filed(tmp_path, monkeypatch):
    import time
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    task = tasks.add("loop", regular=True)
    task["stats"] = {"started": time.time() - 4 * 86400, "active_s": 12120.0, "rounds": 25, "searches": 95, "pages": 33,
                     "candidates": 71, "filed": 1, "reasons": {"repeat of an earlier one": 34, "wrong answer form": 23}}
    tasks.save(task)
    out = tasks.describe(len(tasks.all_tasks()))
    assert "active work time: 3 h 22 min" in out and "rounds: 25, searches: 95, pages opened: 33" in out
    assert "candidates checked: 71, filed: 1 (1.4%), rejected: 70 (98.6%)" in out
    assert "8.1 min per round, 2.1 min per search, 2.8 min per candidate, 202 min per filed item" in out
    assert "repeat of an earlier one 34, wrong answer form 23" in out
    task["stats"].update(filed=0, candidates=0, rounds=0)
    tasks.save(task)
    assert "no item filed yet" in tasks.describe(len(tasks.all_tasks()))


def test_used_up_pages_are_not_opened_again_and_the_prompt_says_where_to_look(tmp_path, monkeypatch):
    import httpx
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    task = tasks.add("Find internships on Internshala or Unstop. Save in excel.", regular=True)
    task["used_pages"], task["queries"] = ["https://listing.example/batch/2028"], ["2028 internships"]
    first = tasks.turn_prompt(task)
    assert "do not open again: https://listing.example/batch/2028" in first and "2028 internships" in first
    task["stats"]["rounds"] += 1
    second = tasks.turn_prompt(task)
    assert "site:internshala.com" in first and "site:unstop.com" in second     # the source changes every round

    box = Toolbox(tmp_path)
    box.used_pages = task["used_pages"]
    monkeypatch.setattr(httpx, "get", lambda *a, **k: pytest.fail("a used-up page must not be fetched"))
    assert "used up in earlier rounds" in box.fetch_url("http://www.listing.example/batch/2028/")


def test_two_different_postings_with_one_link_get_the_listing_reason_not_a_false_duplicate(tmp_path):
    task = {"id": "t11", "prompt": "jobs into excel", "items": []}
    row = "ITEM: {0} Labs Intern\nCompany: {0}\nRole: Intern\nLink: https://jobs.example/batch/2028"
    tasks.add_item(task, row.format("Acme"), tmp_path)
    assert task["links"] == ["https://jobs.example/batch/2028"]
    why = tasks.content_problem(task, row.format("Beta"), tmp_path)
    assert why.startswith("link is a listing page, not the posting") and why != "already in the sheet"
    assert tasks.content_problem(task, row.format("Beta").replace("batch/2028", "acme/42"), tmp_path) == ""


def test_the_first_prompt_shows_the_answer_template(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    task = tasks.add("Find jobs. Give these details as lines: Company, Role, Link. Save in excel.", regular=True)
    assert "ITEM: <short name>\nCompany: ...\nRole: ...\nLink: ...\n" in tasks.turn_prompt(task)
    assert "ITEM: <short name>\n" not in tasks.turn_prompt(tasks.add("find cool projects", regular=True))


def test_a_task_that_names_its_sheet_gets_that_name_on_the_tab_and_in_the_file(tmp_path):
    from openpyxl import load_workbook
    prompt = "Find jobs. create an excel sheet and save all entries in it ,name the sheet as interns."
    task = {"id": "t12", "prompt": prompt, "items": []}
    tasks.add_item(task, "ITEM: Acme Labs Intern\nCompany: Acme\nLink: https://x/1", tmp_path)
    path = Path(task["sheet_file"])
    assert path.name.startswith("interns-") and load_workbook(path).active.title == "interns"
    old = tmp_path / f"{tasks._slug(prompt)}-{tasks.doc_base(task, tmp_path).name.split('-')[-1]}.xlsx"
    old.write_bytes(path.read_bytes())          # a job from before the name was read keeps its own file
    assert tasks.doc_base(task, tmp_path).with_suffix(".xlsx") == old


def test_a_page_is_fetched_once_per_round_in_a_repeating_job(tmp_path, monkeypatch):
    import httpx
    calls = []

    class Resp:
        headers = {"content-type": "text/html"}
        text = "<html><body><p>" + "posting text " * 20 + "</p></body></html>"
        url = "http://x/p"

        def raise_for_status(self):
            pass

    monkeypatch.setattr(httpx, "get", lambda *a, **k: calls.append(a) or Resp())
    box = Toolbox(tmp_path)
    box.fetch_url("http://x/p"), box.fetch_url("http://x/p")
    assert len(calls) == 2                                   # a chat is not limited
    box.fetched = set()
    assert "posting text" in box.fetch_url("http://x/p")
    assert "already opened this page" in box.fetch_url("http://x/p/") and len(calls) == 3


def test_the_already_done_banner_lists_each_name_once_and_at_most_ten(tmp_path):
    box = Toolbox(tmp_path)
    names = [f"Company{i} Intern" for i in range(30)]
    box.avoid = [(n, "filed") for n in names] + [(names[0], "rejected again")]
    out = box._flag_avoided(" ".join(names))
    banner = out.splitlines()[0]
    assert banner.count("(") == 10 and banner.count("Company0 Intern") == 1


def test_a_used_up_list_points_to_its_real_next_page(tmp_path, monkeypatch):
    from assistant.tools import next_page_link
    page = '<a href="/jobs/batch/2028/page/2/">2</a> <a href="/jobs/batch/2028/page/3/">3</a> <a href="/other/page/2">x</a>'
    assert next_page_link(page, "https://x.example/jobs/batch/2028") == "https://x.example/jobs/batch/2028/page/2/"
    assert next_page_link("<a href='/about'>about</a>", "https://x.example/jobs") == ""        # nothing is guessed
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    task = tasks.add("find jobs", regular=True)
    msgs = [{"role": "assistant", "content": "", "tool_calls": [{"id": "c", "function": {"name": "fetch_url", "arguments": '{"url": "https://x.example/jobs/batch/2028"}'}}]},
            {"role": "tool", "tool_call_id": "c", "content": "list ...\n[Next page of this list: https://x.example/jobs/batch/2028/page/2/]"}]
    tasks.use_up_pages(task, msgs)
    assert "Next pages of those lists, not used yet: https://x.example/jobs/batch/2028/page/2/" in tasks.turn_prompt(task)


def test_a_background_job_that_is_a_quick_command_never_builds_an_agent(tmp_path, monkeypatch):
    from assistant import desktop
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    ran = []
    monkeypatch.setattr(desktop, "power", lambda what: ran.append(what) or "Locked the PC.")        # never lock the real PC
    made = []
    task = tasks.add("lock my pc")
    done = tasks.run_one(task, lambda: made.append(1), None, lambda m: None)
    assert ran == ["lock"] and made == [] and done["status"] == "done"


def test_a_pc_job_where_no_tool_was_used_fails_instead_of_reporting_done(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    from assistant import commands
    monkeypatch.setattr(commands, "parse", lambda t: None)       # skip the quick path so the model gets the request

    class Liar:
        def __init__(self):
            self.messages, self.llm = [], None
            self.confirm = self.journal = None

        def run(self, prompt, hints="", **kw):
            self.messages = [{"role": "assistant", "content": "Done, the PC is locked."}]
            return "Done, the PC is locked.", []

    task = tasks.add("lock my pc")
    done = tasks.run_one(task, Liar, None, lambda m: None, results_dir=tmp_path / "r", sleep=lambda s: None)
    assert done["status"] == "failed" and "nothing was done" in done["answer"]


def test_a_browser_busy_on_the_gpu_is_not_a_game():
    busy = (8000, set(), False, {"chrome.exe": 40, "msedge.exe": 30, "firefox.exe": 50})
    g = governor(busy)
    assert g.busy_reason() is None and g.busy_reason() is None        # two readings in a row, still not a game
    g = governor((8000, set(), False, {"chrome.exe": 40, "game2.exe": 70}))
    g.busy_reason()
    assert g.busy_reason() == "game2.exe is using the GPU (70%)"      # a real game next to the browser still counts


def test_a_dns_failure_while_offline_waits_instead_of_counting_a_failed_item(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    up = iter([False, False, True, True])                               # offline for the check and one wait, then back
    monkeypatch.setattr(tasks, "network_up", lambda: next(up, True))
    task = tasks.add("find cool github projects", regular=True)
    waits, runs = [], []

    class FakeAgent:
        def __init__(self):
            self.messages, self.llm = [], object()

        def run(self, prompt, **kw):
            runs.append(1)
            err = "Error: [Errno 11001] getaddrinfo failed" if len(runs) == 1 else "x" * 900
            self.messages = [{"role": "assistant", "content": "", "tool_calls": [{"id": "c", "function": {"name": "fetch_url"}}]},
                             {"role": "tool", "tool_call_id": "c", "content": err}]
            if len(runs) == 3:
                tasks.cancel(task["id"])
            return f"ITEM: project{len(runs)}\n" + "features " * 60, []

    done = tasks.run_one(task, FakeAgent, None, lambda m: None, results_dir=tmp_path / "r", sleep=lambda s: waits.append(s))
    assert waits[0] == 30 and done["bad_turns"] == 0 and "project1" not in done["items"]    # the offline item was redone, not skipped
    assert "project2" in done["items"]


def test_a_dead_website_alone_is_not_the_network_being_down(monkeypatch):
    monkeypatch.setattr(tasks, "network_up", lambda: True)
    assert not tasks.offline_failure([{"role": "tool", "content": "Error: getaddrinfo failed"}])
    monkeypatch.setattr(tasks, "network_up", lambda: False)
    assert tasks.offline_failure([{"role": "tool", "content": "httpx.ConnectError: boom"}])
    assert not tasks.offline_failure([{"role": "tool", "content": "page text"}])


def test_a_big_log_is_rotated_to_one_old_copy(tmp_path):
    log = tmp_path / "worker.log"
    log.write_text("x" * 100)
    tasks.rotate(log, limit=1000)
    assert log.exists() and not (tmp_path / "worker.log.1").exists()      # small: left alone
    log.write_text("y" * 2000)
    tasks.rotate(log, limit=1000)
    assert not log.exists() and (tmp_path / "worker.log.1").read_text() == "y" * 2000
    log.write_text("z" * 2000)
    tasks.rotate(log, limit=1000)
    assert (tmp_path / "worker.log.1").read_text() == "z" * 2000          # the older copy is replaced, not piled up
    tasks.rotate(tmp_path / "missing.log")                                # a log that does not exist yet is fine
