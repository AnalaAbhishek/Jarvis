from tests.conftest import mac_only
from jarvis_brain.agent import _CLAIMS_ACTION


def test_claim_detector_catches_narrated_actions():
    for t in ["Marked Mumbai and Tokyo on the globe.", "Opening Calculator...", "I've opened Safari.", "Switching to focus mode.", "The file has been deleted.", "Done."]:
        assert _CLAIMS_ACTION.search(t), t


def test_claim_detector_ignores_ordinary_answers():
    for t in ["The capital of France is Paris.", "It is Monday 12 October 2026, 00:18 IST.", "Your battery is at 78 percent.", "I can't do that without a language model."]:
        assert not _CLAIMS_ACTION.search(t), t
from jarvis_brain.agent import _ACTION_INTENT, _STATE_QUERY


def test_intent_detectors():
    for t in ["Remember that my favourite colour is blue", "Open the Calculator app", "Please mark Paris on the globe", "Could you play some music"]:
        assert _ACTION_INTENT.search(t), t
    for t in ["What's my battery level?", "Give me a short daily briefing", "what time is it", "What is on my calendar today", "What do you remember about me"]:
        assert _STATE_QUERY.search(t), t
    for t in ["What is the capital of France?", "Explain how a transformer works", "Tell me a joke"]:
        assert not _ACTION_INTENT.search(t) and not _STATE_QUERY.search(t), t


def test_local_models_get_a_short_relevant_tool_list(make_brain, approve_all):
    b = make_brain(approve_all)
    names = lambda t: {d.name for d in b.agent._tool_defs(t, cloud=False)}  # noqa: E731
    assert "memory_remember" in names("Remember that my favourite colour is blue")
    assert "web_search" in names("Search the web for the weather")
    assert "shell_run" not in names("Remember that I like tea")
    assert len(names("hello")) <= 6
    assert len(b.agent._tool_defs("hello", cloud=True)) > 15  # a cloud model sees everything


@mac_only
def test_new_tools_are_offered_to_the_local_model_when_relevant(make_brain, approve_all):
    b = make_brain(approve_all)
    names = lambda t: {d.name for d in b.agent._tool_defs(t, cloud=False)}  # noqa: E731
    assert "ui_inspect" in names("What buttons does Calculator have?")
    assert "browser_close_tabs" in names("Close the both tabs recently opened")
    assert "music_control" in names("Open Spotify and play some music")
    assert {"dev_projects", "dev_run"} <= names("Run the tests for my project")
    assert "files_search" in names("Find my resume file")
    assert "browser_open" in names("open chat gpt")


def test_tool_calls_written_as_text_are_recovered_only_when_exact():
    from jarvis_brain.llm.ollama import text_tool_call

    offered = {"ui_inspect", "ui_type_text"}
    c = text_tool_call('ui_inspect {"app": "TextEdit"}', offered)
    assert c is not None and c.name == "ui_inspect" and c.args == {"app": "TextEdit"}
    c = text_tool_call('```json\n{"name": "ui_type_text", "arguments": {"app": "Notes", "text": "hi"}}\n```', offered)
    assert c is not None and c.name == "ui_type_text" and c.args["text"] == "hi"
    assert text_tool_call('<tool_call>{"name": "ui_inspect", "arguments": "{\\"app\\": \\"X\\"}"}</tool_call>', offered).args == {"app": "X"}
    # Not offered, not a lone call, or ordinary prose: never turned into an action.
    assert text_tool_call('shell_run {"command": "rm -rf ~"}', offered) is None
    assert text_tool_call('I will call ui_inspect {"app": "TextEdit"} now', offered) is None
    assert text_tool_call("The capital of France is Paris.", offered) is None
