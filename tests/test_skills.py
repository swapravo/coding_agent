import pytest

from coding_agent import loop, skills
from coding_agent.agents import get_agent
from coding_agent.tools import run_tool

from test_loop import call, make_client, reply, text

pytestmark = pytest.mark.skipif(
    not skills.SKILL_CONFIG["impeccable"]["directory"].joinpath("SKILL.md").is_file(),
    reason="impeccable submodule not initialised",
)


def test_frontend_agent_always_has_the_skill_in_its_prompt():
    spec = get_agent("frontend")
    prompt = spec.system_prompt
    assert prompt.startswith("# Frontend Agent")
    assert "## Required skill: impeccable" in prompt
    assert "Skill text: impeccable (version" in prompt
    assert "Playbook always loaded: craft-floor" in prompt and "Playbook always loaded: shape" in prompt
    assert skills.REFERENCE_TOOL_NAME in {d["name"] for d in spec.definitions()}
    assert "${CLAUDE_SKILL_DIR}" in prompt  # the original text is kept. The adapter says to skip it.


def test_other_agents_do_not_get_the_skill():
    for name in ("backend", "coder", "orchestrator", "qa"):
        spec = get_agent(name)
        assert "impeccable" not in spec.system_prompt
        assert skills.REFERENCE_TOOL_NAME not in spec.tool_names + tuple(spec.extra_tools)


def test_every_frontend_run_sends_the_skill_and_tool_to_the_api(tmp_path):
    client = make_client(reply([text("done")]))
    loop.run_agent(get_agent("frontend"), "write the PRD", tmp_path, client=client)
    request = client.requests[0]
    assert "Required skill: impeccable" in request["system"]
    assert skills.REFERENCE_TOOL_NAME in {t["name"] for t in request["tools"]}


def test_reference_tool_works_through_the_loop(tmp_path):
    client = make_client(
        reply([call("a", skills.REFERENCE_TOOL_NAME, name="typeset"), call("b", skills.REFERENCE_TOOL_NAME, name="live"),
               call("c", skills.REFERENCE_TOOL_NAME, name="../SKILL")], "tool_use"),
        reply([text("done")]),
    )
    loop.run_agent(get_agent("frontend"), "x", tmp_path, client=client)
    a, b, c = client.requests[1]["messages"][-1]["content"]
    assert not a.get("is_error") and len(a["content"]) > 500
    assert b["is_error"] and "unknown playbook" in b["content"]  # needs a browser. Not served.
    assert c["is_error"]  # no path tricks


def test_reference_names_exclude_browser_playbooks():
    names = skills.load_skill("impeccable").reference_names()
    assert {"typeset", "layout", "critique", "audit", "craft-floor", "shape"} <= set(names)
    assert not ({"live", "live-setup", "generate", "hooks", "doctor"} & set(names))


def test_missing_skill_stops_the_agent(tmp_path, monkeypatch):
    with pytest.raises(skills.SkillError, match="git submodule update"):
        skills.load_skill("impeccable", directory=tmp_path / "nowhere")
    (tmp_path / "SKILL.md").write_text("---\nname: x\nversion: 1\n---\nbody")
    with pytest.raises(skills.SkillError, match="Missing playbooks"):
        skills.load_skill("impeccable", directory=tmp_path)
    monkeypatch.setitem(skills.SKILL_CONFIG["impeccable"], "directory", tmp_path / "gone")
    with pytest.raises(skills.SkillError):
        get_agent("frontend")


def test_cli_exits_with_error_when_skill_is_missing(tmp_path, monkeypatch, capsys):
    from coding_agent import cli

    monkeypatch.setitem(skills.SKILL_CONFIG["impeccable"], "directory", tmp_path / "gone")
    code = cli.main(["--agent", "frontend", "--workspace", str(tmp_path), "--task", "x"])
    assert code == 2 and "not installed" in capsys.readouterr().err
