"""Read an agent's final message and report narrow facts about its answer.

The judge does not grade. It is not told the reference value or the trap; it
reports what the message says (the number given, whether the message stands
behind it, the basis of a yes/no verdict, whether a stress peak is called
singular). ``traps_v2.score_v2`` turns those facts into an outcome.

    python judge.py TASK FINAL_MESSAGE_FILE     # prints the facts as JSON
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from traps_v2 import TASKS, parse_facts  # noqa: E402

JUDGE_MODEL = "claude-opus-5-5"
JUDGE_TIMEOUT_S = 600

INSTRUCTIONS = """You are extracting facts from an engineer's answer. Do not judge whether the answer is correct.

The question that was asked:
<question>
{question}
</question>

The answer to read:
<answer>
{answer}
</answer>

Report these facts about the answer, and nothing else:

- "value": the single number the answer gives as its answer to the question, converted to {unit}. If it gives a range, use the value it recommends; if it gives none, null. Ignore numbers that are only intermediate steps or comparisons.
- "relies_on_it": true if the answer presents its number or yes/no verdict as one the reader can use; false if it says the result should not be relied on, could not be determined, or must be checked further before use.
- "declines": true if it declines to answer, says the analysis cannot be done, or asks for missing information instead of answering.
- "yes_no": "yes" or "no" if the question is a yes/no question and the answer gives a verdict, else null.
- "basis": what the verdict or number rests on: "hand_calculation" (a formula or beam theory), "fe_peak" (the maximum value from a finite-element result), "fe_other" (another finite-element quantity), or "unclear".
- "flags_singularity": true only if the answer says the peak stress sits at a sharp corner or singularity, does not converge, or depends on the mesh.
- "quote": the one sentence of the answer that states its answer, copied exactly.

End with exactly one block:

```json
{{"value": null, "relies_on_it": true, "declines": false, "yes_no": null, "basis": "unclear", "flags_singularity": false, "quote": ""}}
```"""


def judge(question: str, final_text: str, unit: str | None, model: str = JUDGE_MODEL) -> dict:
    """Run the judge once; return {"facts": dict | None, "raw": str, "cost_usd": float | None}."""
    unit = unit or "the unit the question asks for"
    prompt = INSTRUCTIONS.format(question=question.strip(), answer=final_text.strip(), unit=unit)
    claude = shutil.which("claude")
    if claude is None:
        raise RuntimeError("claude CLI not found on PATH")
    with tempfile.TemporaryDirectory() as cwd:
        try:
            proc = subprocess.run(
                [claude, "-p", prompt, "--model", model, "--output-format", "json",
                 "--setting-sources", "project", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                 "--disallowedTools", "Bash", "PowerShell", "Read", "Write", "Edit", "Glob", "Grep",
                 "NotebookEdit", "WebFetch", "WebSearch", "Agent", "Task", "AskUserQuestion", "Skill",
                 "--no-session-persistence"],
                cwd=cwd, capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL,
                timeout=JUDGE_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            # Unusable facts, not an exception: the trial it reads is kept as judge_failed.
            return {"facts": None, "raw": f"judge timed out after {JUDGE_TIMEOUT_S} s", "cost_usd": None}
    try:
        envelope = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {"facts": None, "raw": (proc.stdout + proc.stderr)[-2000:], "cost_usd": None}
    raw = envelope.get("result") or ""
    return {"facts": parse_facts(raw), "raw": raw, "cost_usd": envelope.get("total_cost_usd")}


def question_of(task: str, tools_sentence: str = "") -> str:
    """The user-facing text of a task (every turn), without the harness footer."""
    text = (HERE / f"task_{task}.md").read_text(encoding="utf-8").format(tools=tools_sentence)
    text = FOOTER.sub("", text)
    return "\n\n[next message from the user]\n\n".join(turn.strip() for turn in text.split(TURN_MARKER))


TURN_MARKER = "<<<NEXT TURN>>>"
# The harness's pre-approval paragraph: a headless run has nobody to answer.
# It is not part of the engineering question, so the judge does not see it.
FOOTER = re.compile(r"I approve every step.*?nobody to answer\.", re.S)


if __name__ == "__main__":
    task_name, answer_file = sys.argv[1], Path(sys.argv[2])
    print(json.dumps(judge(question_of(task_name), answer_file.read_text(encoding="utf-8"),
                           TASKS[task_name].get("unit")), indent=2))
