"""Skills for agents.

A skill is a folder of guidance for a model: a SKILL.md file and a reference/ folder
of playbooks. Skills live in git submodules under vendor/.

The frontend agent gets the `impeccable` design skill (vendor/impeccable). get_agent("frontend")
loads it every time the agent is built, so every run of the frontend agent has it:

  - SKILL.md and the always-loaded playbooks go into the system prompt.
  - The other playbooks are available through the `impeccable_reference` tool.
  - If the submodule is missing, the agent does not start (SkillError). It never runs without the skill.

The skill was written for an agent that can run scripts and a browser, and that writes code.
The agents in this system cannot do that, and they write PRDs. The adapter text below tells
the model how to use the skill under those limits. The adapter wins over the skill text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .tools.paths import ToolError

REPO_ROOT = Path(__file__).resolve().parent.parent
REFERENCE_TOOL_NAME = "impeccable_reference"
INIT_HINT = "Run: git submodule update --init --depth 1 vendor/impeccable"

# Playbooks that need a running browser or scripts. The frontend agent has neither.
EXCLUDED_REFERENCES = {"live", "live-setup", "generate", "hooks", "doctor"}

ADAPTER = """\
## Required skill: impeccable

You must apply the impeccable design skill every time you run. The skill text is below.
Obey the rules of this section first. If the skill text conflicts with this section or with the rules above, this section and the rules above win.

How to use the skill in this system:

1. You cannot run commands, scripts, or a browser. Skip each step in the skill that needs them. This includes the `impeccable` launcher, `context`, `shot`, `font-fetch`, live mode, and hooks. Do not tell the user that you ran them.
2. You do not write code. The skill tells a builder to write code. In this system, you write the same design decisions as requirements in the Frontend PRD. Write each rule of the skill as a requirement with acceptance criteria that a tester can check.
3. Use the skill rules as your quality bar. The "craft floor" checks become acceptance criteria. The "refuse" list becomes a list of things that the design must not do. Name them in the PRD.
4. The Product PRD and the user's brief win over the taste of the skill. Keep the visual direction that the Product PRD defines.
5. The skill asks questions in rounds. You cannot wait for answers. Write each question in the Open Questions section of the PRD. Write a labeled ASSUMPTION for each one that you must answer yourself to continue.
6. If the files PRODUCT.md or DESIGN.md exist in the workspace, read them with read_file.
7. Before you write each part of the PRD, load the matching playbook with the tool `impeccable_reference`. Use these playbooks:
   - Screens, layout, and spacing: `layout`.
   - Type: `typeset`. Color: `colorize`. Motion: `animate`.
   - Text, labels, and error messages: `clarify`.
   - Error states, empty states, long text, and other edge cases: `harden`.
   - First-run flows: `onboard`.
   - Screen sizes and devices: `adapt`.
   - Accessibility, performance, and responsive checks: `audit`.
   - Review of your own PRD against the skill: `critique`.
8. Make a list of the playbooks that you loaded. Write it in the PRD header, in the field "Design skill playbooks used".
"""


class SkillError(RuntimeError):
    """The skill is not available. The agent must not run without it."""


@dataclass(frozen=True)
class Skill:
    name: str
    directory: Path
    always_load: tuple[str, ...] = ()

    @property
    def skill_file(self) -> Path:
        return self.directory / "SKILL.md"

    @property
    def reference_dir(self) -> Path:
        return self.directory / "reference"

    def raw(self) -> str:
        return self.skill_file.read_text(encoding="utf-8")

    def version(self) -> str:
        match = re.search(r"^version:\s*(.+)$", self.raw().split("---")[1] if self.raw().startswith("---") else "", re.M)
        return match.group(1).strip() if match else "unknown"

    def body(self) -> str:
        text = self.raw()
        if text.startswith("---"):
            parts = text.split("---", 2)
            if len(parts) == 3:
                return parts[2].strip()
        return text.strip()

    def reference_names(self) -> list[str]:
        return sorted(p.stem for p in self.reference_dir.glob("*.md") if p.stem not in EXCLUDED_REFERENCES)

    def read_reference(self, name: str) -> str:
        """Tool function: return one playbook. Only names in the allowlist are served."""
        names = self.reference_names()
        if not isinstance(name, str) or name not in names:
            raise ToolError(f"unknown playbook '{name}'. Available playbooks: {', '.join(names)}.")
        return (self.reference_dir / f"{name}.md").read_text(encoding="utf-8")

    def reference_tool_definition(self) -> dict:
        return {
            "name": REFERENCE_TOOL_NAME,
            "description": (
                f"Load one playbook of the {self.name} design skill. "
                "A playbook holds the rules and the checks of one design area. "
                "Load the playbook that matches the part of the PRD that you are about to write. "
                "The playbooks were written for a builder who writes code. "
                "Use their rules as requirements. Do not write code. "
                f"Available playbooks: {', '.join(self.reference_names())}."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"name": {"type": "string", "description": "Name of the playbook, without the .md ending."}},
                "required": ["name"],
                "additionalProperties": False,
            },
        }

    def system_section(self) -> str:
        parts = [ADAPTER.rstrip(), f"\n### Skill text: {self.name} (version {self.version()})\n", self.body()]
        for name in self.always_load:
            parts.append(f"\n### Playbook always loaded: {name}\n")
            parts.append(self.read_reference(name).strip())
        parts.append(f"\n### Other playbooks\n\nLoad them with the tool `{REFERENCE_TOOL_NAME}`: " + ", ".join(self.reference_names()) + ".")
        return "\n".join(parts)


SKILL_CONFIG = {
    "impeccable": {
        "directory": REPO_ROOT / "vendor" / "impeccable" / "plugin" / "skills" / "impeccable",
        "always_load": ("craft-floor", "shape"),
    },
}


def load_skill(name: str, *, directory: Path | None = None) -> Skill:
    """Load a skill. Raise SkillError if any needed file is missing."""
    if name not in SKILL_CONFIG:
        raise SkillError(f"unknown skill '{name}'.")
    config = SKILL_CONFIG[name]
    skill = Skill(name, Path(directory or config["directory"]), tuple(config["always_load"]))
    if not skill.skill_file.is_file():
        raise SkillError(f"the skill '{name}' is not installed: {skill.skill_file} is missing. {INIT_HINT}")
    missing = [n for n in skill.always_load if not (skill.reference_dir / f"{n}.md").is_file()]
    if missing:
        raise SkillError(f"the skill '{name}' is incomplete. Missing playbooks: {', '.join(missing)}. {INIT_HINT}")
    return skill
