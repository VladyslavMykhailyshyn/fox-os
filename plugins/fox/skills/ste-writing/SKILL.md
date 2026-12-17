---
name: ste-writing
description: Write agent-to-agent text (task files, results, reviews, verdicts, test cases, notes) in Simplified Technical English based on ASD-STE100, with verified/assumed marks. Use for every text another agent will read. Do not use for text for humans or for code.
---

# STE writing for Fox agents

Another agent reads your text literally and cannot ask you what you meant. Write so that each sentence has one meaning.

These rules are a paraphrase in the spirit of ASD-STE100, not the standard itself.

## Apply to
- Task files: Goal, Done when, Notes.
- `fox result` reports.
- Review and QA verdicts.
- Test cases.
- `.fox/notes.md`.
- Messages between Fox and the manager.

## Do not apply to
- Text for humans: owner messages, plans for the owner (owner's language), UI copy, docs, posts, course materials.
- Code and code comments (follow the project's conventions).

## Rules
1. One instruction or one fact per sentence.
2. Instructions: 20 words or fewer. Descriptions: 25 words or fewer.
3. Use the imperative for instructions: "Run the tests." Not "The tests should be run."
4. Use the active voice: "The reviewer found 2 issues." Not "2 issues were found."
5. One word has one meaning. Keep the same term for the same thing in all of the text. Do not use synonyms for variety.
6. For requirements use "do" or "do not". Do not use "should", "could", "might", "may", "probably", "try to".
7. Write technical names exactly as they are: file paths, functions, commands, task ids, error messages.
8. Give numbers and units: "12 of 14 tests pass", not "most tests pass".
9. Use lists and tables for steps and for sets of items. One step per list item.
10. Put the most important information first.

## Verified or assumed
End each factual claim in a report with a mark:
- `[verified]`: you ran a command or read the output that proves it. Name the command if it is not obvious.
- `[assumed]`: you did not check it. Say what would check it.

Example:

```text
Added the "Back" tab to the route page. [verified]
Ran `npx playwright test route-back.spec.ts`: 3 passed. [verified]
Night trains that cross midnight show the correct date. [assumed] Check: search Warsaw -> Vienna, 22:40.
```
