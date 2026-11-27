"""Research jobs done by code (research.py), and the agent checks that came out of jobs 47 and 49."""

import json
import tempfile
from pathlib import Path

import pytest

from assistant import research, skills, tasks
from assistant.agent import EXAMPLE_MSG, Agent, cut_bot_tail
from assistant.prompts import RESULT_NOTE, VOICE_NOTE
from assistant.tools import Toolbox

@pytest.fixture(autouse=True)
def _temp_is_not_appdata(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))     # pytest's temp folder lives under the real one, which is never written to


JOB_47 = "Run a regular job to find all relevant info about these 2 projects and write them in a doc  ,keep surfing on internet"


class Script:
    """A model that replays fixed replies and records what it was sent."""

    def __init__(self, *replies):
        self.replies, self.seen = list(replies), []

    def chat(self, messages, tools=None, on_token=None, deadline=None):
        self.seen.append([dict(m) for m in messages])
        return self.replies.pop(0), {}


def say(text):
    return {"role": "assistant", "content": text}


def call(name, **args):
    return {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function",
                                                                 "function": {"name": name, "arguments": json.dumps(args)}}]}


def test_which_requests_are_research_and_which_ask_back():
    assert research.applies(JOB_47) and research.applies("research the projects described in 'C:\\x\\a.md'")
    assert not research.applies("find internships above 50k and save them in an excel")     # rows in a sheet: not this path
    assert not research.applies("make a word doc about my day")
    assert research.question(JOB_47).startswith("Which projects do you mean?")              # points at something not given
    assert research.question("research these 2 projects: Crux Finder and Agentic Courtroom") == ""
    assert research.question("research vector databases on the web") == ""


def test_a_request_for_a_repeating_job_in_words_is_one(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    assert tasks.add(JOB_47)["regular"] and not tasks.add("what is 2+2")["regular"]


def test_the_pointing_request_is_answered_with_a_question_and_no_model(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    done = tasks.run_one(tasks.add(JOB_47), lambda: 1 / 0, None, lambda m: None, results_dir=tmp_path / "results")
    assert done["status"] == "failed" and done["answer"].startswith("Which projects do you mean?")


def _job(tmp_path, regular=False):
    repo = tmp_path / "new repo"
    repo.mkdir()
    (repo / "p1.md").write_text("# Crux Finder\nfinds the crux of a disagreement between papers", encoding="utf-8")
    (repo / "p2.md").write_text("# Courtroom\nagents argue a purchase dispute", encoding="utf-8")
    prompt = (f"I want you to research the projects described in these two files: '{repo / 'p1.md'}' and '{repo / 'p2.md'}'. "
              f"Create a new file named 'research.txt' in '{repo}' and save your final summary there.")
    return tasks.add(prompt, regular=regular), repo


def _fakes(searched):
    def plan(text):
        name = "Crux Finder" if "Crux" in text else "Agent Courtroom"
        return json.dumps({"name": name, "summary": f"{name} does a thing.", "queries": [f"{name} q1", f"{name} q2"]})

    def search(query, page=1):          # one page of results, like a small engine
        if page > 1:
            return []
        searched.append(query)
        return [f"https://{query.replace(' ', '-')}.org/{i}" for i in (1, 2)]

    def judge(text):
        return json.dumps({"relevant": text.count("/1)") == 1, "title": "Tool " + text.split("PAGE (")[1].split(")")[0][-9:],
                           "kind": "tool", "what": "It does the same thing.", "relation": "Close, but closed source."})
    return dict(plan=plan, search=search, judge=judge, fetch=lambda url: f"{url} " + "page text " * 80)


def test_a_round_reads_the_files_searches_judges_and_writes_the_named_file(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path / "home"))
    (task, repo), searched, log = _job(tmp_path), [], []
    assert research.run_round(task, tmp_path / "results", log.append, **_fakes(searched)) == 4
    assert searched == ["Crux Finder q1", "Crux Finder q2", "Agent Courtroom q1", "Agent Courtroom q2"]   # every search swept at once
    text = (repo / "research.txt").read_text(encoding="utf-8")                   # the file and folder the request named (a path with a space)
    assert "# Crux Finder" in text and "# Agent Courtroom" in text and text.count("What it is:") == 4
    monkeypatch.setattr(research, "more_queries", lambda *a, **k: [])            # no new searches of any kind
    assert research.run_round(task, tmp_path / "results", log.append, **_fakes(searched)) == 0          # nothing new is left
    assert len(searched) == 4 and len(task["research"]["found"]) == 4 and task["research"]["dry"] == 1
    saved = tasks.load(task["id"])
    assert saved["doc_file"] == str(repo / "research.txt") and len(saved["research"]["seen"]) == 8      # a restart carries on from here
    assert research.answer(task).startswith(f"Done, it's saved in {repo / 'research.txt'}. I collected 8 things")


def test_out_of_searches_it_asks_for_new_ones_and_a_bad_form_drops_only_that_page(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path / "home"))
    (task, repo), searched = _job(tmp_path), []
    fakes = _fakes(searched)
    research.run_round(task, None, lambda m: None, **fakes)
    fakes["plan"] = lambda text: json.dumps({"name": "x", "summary": "y", "queries": ["Crux Finder q1", "a new angle"]})
    fakes["judge"] = lambda text: "not json"
    assert research.run_round(task, None, lambda m: None, **fakes) == 0
    assert searched[4] == "a new angle" and "Crux Finder q1" not in searched[4:5] and len(task["research"]["found"]) == 4


def test_no_named_file_goes_to_the_results_folder_as_word_when_a_doc_is_asked(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path / "home"))
    task = tasks.add("research vector databases on the web and write it in a doc")
    out = research.out_path(task, tmp_path / "results")
    assert out.parent == tmp_path / "results" and out.suffix == ".docx"
    research.run_round(task, tmp_path / "results", lambda m: None, **_fakes([]))
    from docx import Document
    assert any("Read and judged close" in p.text for p in Document(out).paragraphs)


def test_a_one_off_research_job_runs_its_rounds_and_ends_with_the_file(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path / "home"))
    task, repo = _job(tmp_path)
    fakes = _fakes([])
    real = research.run_round
    monkeypatch.setattr(research, "run_round", lambda t, d, log, llm=None, between=None, sleep=None: real(t, d, log, between=between, **fakes))

    class NoAgent:
        llm, messages = object(), []
    done = tasks.run_one(task, NoAgent, None, lambda m: None, results_dir=tmp_path / "results", sleep=lambda s: None)
    assert done["status"] == "done" and tasks.stats_of(done)["rounds"] == research.ROUNDS and len(done["research"]["found"]) == 8   # round 2 ran code-made searches
    assert "research.txt" in done["answer"] and (repo / "research.txt").is_file()
    from assistant import wa_inbox
    assert wa_inbox.candidate_paths(done)[0] == str(repo / "research.txt")       # so the phone gets the file even with a space in its path


# ---------------------------------------------------------------- the agent checks
def _word_notes():
    return skills.render([skills.load_skills()["word"]])


def test_the_skill_example_run_as_it_stands_is_refused_and_real_content_runs():
    notes = _word_notes()
    recipe = notes.split("```python\n")[1].split("```")[0]
    box = Toolbox(tempfile.mkdtemp())
    llm = Script(call("run_python", code=recipe.replace('("Pen", "2", "1.50")', '["Pen", "2", "1.50"]')), say("Which projects?"))
    out, _ = Agent(llm, box, confirm=None, verify_code=False).run("write these 2 projects in a doc", hints=notes)
    assert out == "Which projects?" and llm.seen[1][-1]["content"].startswith(EXAMPLE_MSG)
    assert not (box.workspace / "letter.docx").exists()                          # the sample file was never made
    real = ('from docx import Document\nd = Document()\nd.add_heading("Crux Finder", level=0)\n'
            'd.add_paragraph("It finds the crux of a disagreement.")\nd.save("crux.docx")\nprint("saved crux.docx")')
    llm = Script(call("run_python", code=real), say("saved crux.docx"))
    Agent(llm, box, confirm=None, verify_code=False).run("write about crux finder in a doc", hints=notes)
    assert (box.workspace / "crux.docx").exists()


def test_recipes_that_make_their_own_sample_data_may_run_as_written():
    assert "only shows the shape" not in skills.render([skills.load_skills()["excel_budget"]])
    assert "only shows the shape" in _word_notes()


def test_a_folder_the_user_wrote_in_the_request_needs_no_second_yes(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path / "home"))
    target, other = tmp_path / "new_repo", tmp_path / "new"
    target.mkdir()
    other.mkdir()
    box = Toolbox(tmp_path / "ws", sandbox=tmp_path / "ws")
    asked = []
    refuse = lambda name, args: asked.append(name) or False                      # a background job: nobody answers
    llm = Script(call("write_file", path=str(target / "research.txt"), content="findings"), say("saved"),
                 call("write_file", path=str(other / "x.txt"), content="no"), say("not saved"))
    agent = Agent(llm, box, confirm=refuse, verify_code=False, faithful=False)
    agent.run(f"save your summary as research.txt in '{target}'")
    assert (target / "research.txt").read_text(encoding="utf-8") == "findings" and asked == []
    agent.run(f"save your summary as research.txt in '{target}'")                # a different folder is still asked about
    assert not (other / "x.txt").exists() and asked == ["write_file"]


def test_the_voice_reminder_rides_on_every_call_and_is_never_stored():
    llm = Script(call("list_dir", path="."), say("Here you go. Let me know if you need any further assistance or adjustments."))
    agent = Agent(llm, Toolbox(tempfile.mkdtemp()), confirm=None)
    out, _ = agent.run("what's in my folder")
    assert llm.seen[0][-1]["content"].endswith(VOICE_NOTE) and llm.seen[1][-1]["role"] == "tool"
    assert llm.seen[1][-1]["content"].endswith(RESULT_NOTE)          # after a tool: report what it really returned
    assert not any(VOICE_NOTE in (m.get("content") or "") for m in agent.messages)
    assert out == "Here you go." == agent.messages[-1]["content"]                # the customer-service sign-off is cut


def test_only_a_sign_off_is_cut():
    assert cut_bot_tail("It costs 1.50 now. I hope this helps!") == "It costs 1.50 now."
    assert cut_bot_tail("Done, saved it.\nFeel free to ask if you have any questions.") == "Done, saved it."
    assert cut_bot_tail("Let me know which one you want?") == "Let me know which one you want?"
    assert cut_bot_tail("I hope this helps!") == "I hope this helps!"            # never an empty reply


def test_addresses_in_a_repeating_jobs_round_note_are_not_the_users(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    task = tasks.add("find cool github projects", regular=True)
    task["used_pages"] = ["https://github.com/a/b"]
    assert "https://github.com/a/b" in tasks.round_note(task) and tasks.turn_prompt(task).startswith("find cool github projects\n\n(Repeating job.")
    llm = Script(say("ITEM: x"))
    Agent(llm, Toolbox(tempfile.mkdtemp()), confirm=None).run(task["prompt"], hints=tasks.round_note(task))
    assert len(llm.seen) == 1                                                    # not sent back to "fetch the URL you gave"


def test_a_dropped_lookup_is_tried_again_and_never_uses_up_the_search_or_the_page(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(tasks, "network_up", lambda: True)
    (task, repo), searched, fails = _job(tmp_path), [], {"n": 0}
    fakes = _fakes(searched)

    def flaky(url):
        fails["n"] += 1
        if fails["n"] <= 1:                                 # one dropped lookup
            raise OSError("getaddrinfo failed")
        return f"{url} " + "page text " * 80
    fakes["fetch"] = flaky
    dead = fakes["search"]
    fakes["search"] = lambda q, page=1: dead(q, page) if "Crux" in q else 1 / 0     # the second topic's search never goes through
    assert research.run_round(task, None, lambda m: None, sleep=lambda s: None, **fakes) == 2
    crux, court = task["research"]["topics"]
    assert crux["used"] == ["Crux Finder q1", "Crux Finder q2"] and "dead" not in research.catalog(task).counts()
    assert court["used"] == [] and court["queries"][0] == "Agent Courtroom q1"                # still first in line for the next round


def test_repeats_send_the_search_one_page_deeper_then_to_a_new_angle(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path / "home"))
    task = tasks.add("research vector databases on the web")
    calls, log = [], []

    def search(query, page=1):          # the same top links for every search, new ones only deeper
        calls.append((query, page))
        top = [f"https://a.org/top/{i}" for i in (1, 2)] + [f"https://same.org/{i}" for i in (1, 2, 3, 4)]
        return top if page == 1 else [f"https://b.org/{query.replace(' ', '-')}/p{page}"] if page <= 3 else []

    fakes = dict(plan=lambda text: json.dumps({"name": "VDB", "summary": "s", "queries": ["vector db one", "vector db two"]}),
                 search=search, fetch=lambda url: f"{url} " + "words " * 80, papers=False,
                 judge=lambda text: json.dumps({"relevant": True, "title": "t", "kind": "tool", "what": "w", "relation": "r"}))
    research.run_round(task, tmp_path, log.append, **fakes)
    assert calls == [("vector db one", 1), ("vector db one", 2), ("vector db one", 3), ("vector db one", 4)]
    assert sum("same.org" in u for u in task["research"]["seen"]) <= research.PER_SITE      # one site cannot fill a round
    research.run_round(task, tmp_path, log.append, **fakes)
    assert calls[4:6] == [("vector db two", 1), ("vector db two", 2)] and any("page 1): vector db two -> 6 results, 0 new" in m for m in log)
    assert research.catalog(task).has("b.org/vector-db-two/p2")                  # the repeats were not the end of it


def test_a_copy_at_another_address_is_not_judged_twice_and_runs_dry_say_so(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path / "home"))
    task, judged, log = tasks.add("research vector databases on the web"), [], []
    fakes = dict(plan=lambda text: json.dumps({"name": "VDB", "summary": "s", "queries": ["vector db one"]}),
                 search=lambda q, page=1: ["https://m1.org/x", "https://m2.org/x"] if page == 1 else [],
                 fetch=lambda url: "the same article " * 80, papers=False,
                 judge=lambda text: judged.append(1) or json.dumps({"relevant": False}))
    for _ in range(research.DRY_ROUNDS + 1):
        research.run_round(task, tmp_path, log.append, **fakes)
    assert len(judged) == 1 and any("copy of a page already read" in m for m in log)
    assert task["research"]["dry"] >= research.DRY_ROUNDS and any("nothing new for" in m for m in log)


def test_papers_are_asked_for_when_the_request_says_papers_and_keep_real_titles(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path / "home"))
    task = tasks.add("find research papers on llm debate for dispute resolution")
    paper = {"key": "paper:debate", "url": "https://arxiv.org/abs/1", "title": "Debate Helps", "who": "A. B", "year": 2024,
             "text": "Debate Helps\nA. B (2024)\n\n" + "abstract words " * 20}
    pages = {"n": 0}
    real = research.paper_search
    monkeypatch.setattr(research, "paper_search", lambda q, page=1: [paper] if page == 1 else [])
    research.run_round(task, tmp_path, lambda m: None, search=lambda q, page=1: [],
                       fetch=lambda u: pages.__setitem__("n", 1), plan=lambda t: json.dumps({"name": "D", "summary": "s", "queries": ["llm debate disputes"]}),
                       judge=lambda t: json.dumps({"relevant": True, "title": "guess", "kind": "x", "what": "w", "relation": "r"}))
    f = task["research"]["found"]
    assert len(f) == 1 and f[0]["kind"] == "paper" and f[0]["title"] == "Debate Helps (A. B, 2024)" and pages["n"] == 0
    assert research.PAPERS_RE.search(task["prompt"]) and not research.PAPERS_RE.search("research vector databases")
    assert real is not research.paper_search


def test_links_named_in_a_kept_page_are_opened_next_round(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path / "home"))
    task, opened = tasks.add("research vector databases on the web"), []

    def fetch(url):
        opened.append(url)
        return f"{url} see also https://github.com/acme/vdb. " + "words " * 80
    fakes = dict(plan=lambda text: json.dumps({"name": "VDB", "summary": "s", "queries": ["vector db one"]}),
                 search=lambda q, page=1: ["https://blog.org/a"] if page == 1 else [], fetch=fetch, papers=False,
                 judge=lambda text: json.dumps({"relevant": True, "title": "t", "kind": "tool", "what": "w", "relation": "r"}))
    research.run_round(task, tmp_path, lambda m: None, **fakes)
    assert research.catalog(task).get("github.com/acme/vdb")["status"] == "new"
    research.run_round(task, tmp_path, lambda m: None, **fakes)
    assert opened == ["https://blog.org/a", "https://github.com/acme/vdb"]


def test_the_catalog_keeps_one_row_per_thing_and_ranks_by_the_topic():
    from assistant import catalog
    catalog._selftest()


def test_nothing_found_is_lost_from_the_write_up(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path / "home"))
    task = tasks.add("find research papers on llm debate for dispute resolution")
    many = [{"url": f"https://arxiv.org/abs/2501.{i:05d}", "title": f"Paper number {i} on debate", "abstract": "debate " * 30,
             "who": "A", "year": 2025} for i in range(60)]
    research.run_round(task, tmp_path, lambda m: None, search=lambda q, page=1: [], fetch=lambda u: "", cites=False,
                       papers=lambda q, page=1: many if page == 1 else many[:10],      # page 2 repeats: no new rows
                       plan=lambda t: json.dumps({"name": "D", "summary": "s", "queries": ["llm debate disputes"]}),
                       judge=lambda t: json.dumps({"relevant": False}))
    cat = research.catalog(task)
    assert sum(cat.counts().values()) == 60 and cat.counts()["new"] == 60 - research.JUDGE_PER_ROUND
    text = research.document(task)
    assert f"({60 - research.JUDGE_PER_ROUND} not read yet)" in text and text.count("[paper] https://arxiv.org/abs/") == 60 - research.JUDGE_PER_ROUND


def test_one_arxiv_paper_is_one_address():
    urls = ["https://arxiv.org/html/2509.06586", "https://arxiv.org/abs/2509.06586", "http://arxiv.org/abs/2509.06586v2",
            "https://arxiv.org/pdf/2509.06586", "https://doi.org/10.48550/arxiv.2509.06586"]
    assert {research.norm_url(u) for u in urls} == {"arxiv:2509.06586"}
    assert research.norm_url("https://www.x.org/a/") == "x.org/a"


def test_new_search_ideas_come_from_code_when_the_model_gives_none(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    t = {"name": "Personal AI Assistant", "summary": "a local jarvis", "used": ["Personal AI Assistant github repo"]}
    got = research.more_queries(lambda text: "not json", t)
    assert len(got) == 5 and "Personal AI Assistant github repo" not in got


def test_repeating_jobs_take_turns(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path / "home"))
    a, b = tasks.add("regular job: research x on the web"), tasks.add("regular job: research y on the web")
    a["turn_at"] = 100.0
    tasks.save(a)
    assert tasks.next_task()["id"] == b["id"]


def test_kept_finds_seed_searches_when_the_angles_are_used_up(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    monkeypatch.setattr(research, "ANGLES", ())
    t = {"name": "Personal AI Assistant", "summary": "", "used": []}
    got = research.more_queries(lambda text: "{}", t, "web", ["OpenJarvis: a local assistant (A, 2025)"])
    assert got == ["open source alternatives to OpenJarvis", "projects similar to OpenJarvis"]


def test_a_failed_search_plan_becomes_a_training_row(tmp_path, monkeypatch):
    monkeypatch.setenv("FORGE_HOME", str(tmp_path))
    research.more_queries(lambda text: "not json", {"name": "Personal AI Assistant", "summary": "a local jarvis", "used": []})
    import importlib.util
    spec = importlib.util.spec_from_file_location("ex", "scripts/export_research_judge.py")
    ex = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ex)
    plan = [r for r in ex.rows() if r["category"] == "research_plan"]
    assert len(plan) == 1 and len(json.loads(plan[0]["messages"][2]["content"])["queries"]) == 5


def test_a_row_sharing_under_two_topic_words_is_not_sent_to_the_model():
    t = {"name": "FastLLM", "summary": "running larger llms faster on a small laptop gpu with quantization and offloading"}
    words = research.topic_words(t)
    assert research.off_topic(words, {"title": "NashOpt: a Python library for Nash equilibria", "body": "games"})
    assert not research.off_topic(words, {"title": "Fast LLM quantization", "body": "offloading layers to cpu"})
    assert not research.off_topic(research.topic_words({"name": "x", "summary": "tiny"}), {"title": "a", "body": "b"})


def test_the_topic_word_filter_never_drops_a_web_page():
    t = {"name": "FastLLM", "summary": "running larger llms faster on a small laptop gpu with quantization and offloading"}
    assert not research.off_topic(research.topic_words(t), {"kind": "web", "title": "OpenJarvis", "body": "personal ai"})
