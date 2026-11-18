"""An agent without the terminal UI, for the stress bench and the training-data generator (also on Kaggle/Linux).

Same settings as tui.Jarvis.make_agent(background=True) and the same skill notes as tui.Jarvis.hints_for, minus the
laptop-only parts (the write jail, remembered examples)."""

from . import skills
from .agent import Agent
from .tools import Toolbox


def make_agent(llm, workspace):
    """(agent, hints_for). hints_for(text) -> (notes to add under the request, names of the skills used)."""
    agent = Agent(llm, Toolbox(workspace), confirm=lambda name, args: True, max_steps=14, max_history=200)
    found = skills.load_skills()

    def hints_for(text):
        picked = skills.match(text, found, ())
        return skills.render(picked), [s.name for s in picked]

    return agent, hints_for
