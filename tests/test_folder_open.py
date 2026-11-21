from assistant import commands, desktop


def test_folder_inside_a_known_folder():
    assert commands.parse("open resume folder in downloads") == {"action": "open_folder", "path": "downloads/resume"}
    assert commands.parse("in download folder open folder resume") == {"action": "open_folder", "path": "download/resume"}
    assert commands.parse("open the reports folder in my documents")["path"] == "documents/reports"
    assert commands.parse("open downloads") == {"action": "open_folder", "path": "downloads"}


def test_close_names_and_suggestions(tmp_path, monkeypatch):
    (tmp_path / "resume").mkdir()
    (tmp_path / "Project Reports").mkdir()
    assert desktop._closest_child(tmp_path, "resumes").name == "resume"
    assert desktop._closest_child(tmp_path, "reports").name == "Project Reports"
    assert desktop._closest_child(tmp_path, "photos") is None
    monkeypatch.setattr(desktop, "_search_roots", lambda: [tmp_path])
    assert desktop.similar_folders("resumee")[0].endswith("resume")
    monkeypatch.setattr(desktop, "resolve_folder", lambda spec: None)
    msg = desktop.open_folder("resumee")
    assert "Similar folders:" in msg and "resume" in msg
