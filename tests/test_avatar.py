from assistant import avatar


def test_state():
    assert avatar.state_of(True, True) == "talk"
    assert avatar.state_of(False, True) == "listen"
    assert avatar.state_of(False, False) == "idle"


def test_the_face_draws():
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError:
        return                       # no display
    c = tk.Canvas(root, width=avatar.SIZE, height=avatar.SIZE)
    avatar.draw_face(c, 1.0, False)
    avatar.draw_face(c, 0.0, True)
    assert len(c.find_all()) > 10
    root.destroy()
