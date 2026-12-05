# Writing skills with a cloud model, running them locally

A skill is data: a goal template plus a few flags. A strong model (any chat
UI, including free ones) can write the good prompt **once**; afterwards the
skill runs on your local Ollama model with no per-use cost.

**Privacy:** the authoring chat only needs a *description* of the task.
Don't paste page text, file contents or secrets into it. The skill never
contains page or file text, only the instruction.

## Steps

1. Paste the prompt below into the cloud model, filling in the task line.
2. Copy the JSON it returns.
3. Side panel -> Skills -> **Import skill…** -> paste -> **Import as draft**.
4. **Review draft**, edit if needed, **Approve**. Imports are always drafts;
   a `status` field in the JSON is ignored.
5. **Run** it on a real page with the local model. If the local model
   struggles, go back to step 1 and ask the cloud model to make the goal
   more explicit (shorter sentences, an exact output format).

## Prompt to give the cloud model

```
I use a local assistant with a small (3B-class) model. Write ONE reusable
"skill" for this task: <DESCRIBE THE TASK>.

Return only a JSON object with exactly these fields:
- name: short title (max 80 chars)
- purpose: one sentence (max 500)
- trigger_text: space-separated keywords someone would type to find it (max 500)
- goal_template: the instruction the small model receives on every run
  (max 1000 chars). Be explicit and literal: state the output format and
  length, say what to do when information is missing, and write for a weak
  model: short sentences, no ambiguity. The page or file content is supplied
  separately, so do not include placeholders for it.
- needs_page: true if it operates on the current web page
- needs_file: true if it needs a local file
- expected_action_type: "answer" for read-and-respond tasks, "draft_fill"
  only if the output is text to type into a form field
- checks: a note to the human reviewer on how to judge a good result (max 1000)

No markdown fences, no commentary.
```

Example result (what you paste into Import):

```json
{"name": "3-bullet summary", "purpose": "Summarize the current page briefly.",
 "trigger_text": "summarize summary page bullets",
 "goal_template": "Summarize the page in exactly 3 bullet points. Each bullet is one short sentence. If the page has little text, say so.",
 "needs_page": true, "needs_file": false, "expected_action_type": "answer",
 "checks": "3 bullets, no invented facts."}
```

You can also import a list of such objects, or a skill from **Export**.
