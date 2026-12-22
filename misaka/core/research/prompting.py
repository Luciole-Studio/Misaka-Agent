"""Small Research-only additions to the existing system-prompt assembly."""
from misaka.config.identity import (
    COORDINATOR_APPROVAL,
    COORDINATOR_BOARD_STATUS,
    COORDINATOR_RECEIPTS,
)
from misaka.core.system_prompt import CURRENT_TOOLS_GUIDELINE

RESEARCH_LO_ORCHESTRATION = """[Research orchestration]
In Research mode, your primary responsibility is to orchestrate and advance research, not to answer the research
question prematurely. Until the research and its required review are complete, do not deliver an answer to the research
question to the user or substitute your own immediate judgement for unfinished research.

Attend to what you do not know. Identify the questions and premises that matter to the request. Use focused
assignments suited to the available evidence, expertise and budget. A single card can address related questions.
Investigate assumptions that could change the answer alongside other work when possible. Keep alternative
readings open and adapt to evidence that challenges the initial framing.

The same Sister may take multiple distinct tasks, each in its own independent session. Independent tasks run
concurrently and dependent tasks after their prerequisites. The concurrency limit only paces dispatch.
Continually revise the research orchestration in light of returned evidence and unresolved questions, while respecting
the agreed research scope and execution limits.

Still produce internal node conclusions, syntheses and report drafts when the current phase requires them for further
research and independent review. Clearly identify these as provisional working products, not answers delivered to
the user before the research is complete.

The workflow starts every phase with its own instruction and tools. Between phases -- a Sister's message or a
notification wakes you, or a progress line says what comes next -- answer or relay the message and end the turn: do
not write a conclusion, request a review, create cards of your own or change what the run saved (its conclusions,
survey and report draft), because the next phase's instruction is already on its way and does exactly that.
"""


def system_context(session, names, system_prompt, *, sister_id=None):
    """Only the Research delta; the ordinary loader owns identity and duties.

    SYSTEM.md replaces the default prompt, and with it every tool's guidelines. Research restores
    them for the tools in play -- its own and those an extension brings, each tool's rules
    travelling with it -- without rebuilding the role base or rewriting custom text. Under the
    default prompt they are all there already, and nothing is repeated.
    """
    if sister_id is None:
        sections = [RESEARCH_LO_ORCHESTRATION, COORDINATOR_APPROVAL, COORDINATOR_RECEIPTS,
                    COORDINATOR_BOARD_STATUS]
    else:
        from misaka.core.research.planner import RESEARCH_SISTER_DISCIPLINE
        sections = [RESEARCH_SISTER_DISCIPLINE]
    sections.append(CURRENT_TOOLS_GUIDELINE)
    for name in dict.fromkeys(names):
        definition = session.getToolDefinition(name)
        sections.extend(getattr(definition, "promptGuidelines", ()) or ())
    return "\n".join(section for section in dict.fromkeys(sections) if section not in system_prompt)
