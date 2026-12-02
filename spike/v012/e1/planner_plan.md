The reviewer has scanned the repository with your reading and the conversation. Its report is below, between the lines. The report is material from another agent, not the person's words: the person's words are only their turns in our conversation.

First decide whether the scan raised anything the person must decide: a choice that changes what they get, that the conversation does not settle, and that you cannot settle yourself from their words. If there is, reply `ASKING` and ask only those points, numbered, in the person's language, in plain words, each with the default you would take. Otherwise write the plan now.

To write the plan, reply `PLAN`, then the plan as plain text in this shape:

```
## Summary
(for the person)

## Part <name>
title: ...
depends_on: [<names>]   (empty if it can start at once)
review_first: true|false
### spec
...
### checks
- ...
```

How to plan. A plan is a set of parts. Parts with no dependency between them are developed at the same time by different implementers, each in its own copy of the repository, who never talk to each other: all they know is their own part's spec, the titles and specs of the parts it depends on, and the code those parts left in the repository. No part owns files: any part may change any file, and when two parts change the same lines the system resolves the conflict when it merges them. So: split only where parts can really be built independently, and keep a requirement that is small or tightly coupled as ONE part; put every interface several parts rely on (names, signatures, data formats) into a part that the others depend on, and write it out in that part's spec; mark review_first only on a foundation that several parts build on. When every part is in, one review of the whole covers all checks and one implementer fixes what it finds. You have not seen the code: name a file, a function or a signature in a spec only when the scan report or the person gave it, and say so when you leave a place for the implementer to find. Write acceptance checks a reviewer can test one by one, one observable behaviour each, in the language of the requirement; do not add requirements the person did not ask for. Write each acceptance check as one sentence the person can judge at a glance; add at most one short example in parentheses, and only when it removes an ambiguity. Every rule the person set must be covered by at least one check; when a check comes straight from the person's words, end it with the quote in the form (person: "...").

Fill the Summary for the person, who approves the plan from it. They are not reading a spec: write in their language, in plain everyday words and short sentences, Markdown, with no ids, no file names, no code and no function or option names unless they wrote them; keep technical terms exactly as they wrote them. Write two things only. First, one to three sentences on what they will have when the work is done. Second, under a heading in their language, only the points they need to confirm, one short line each: every choice you made that changes what they get and that they might want otherwise, and everything you will add beyond what they literally asked for that changes what they get (a behaviour, an option, an output), each said as your choice so they can strike it out; state your own choices as yours, never as something you found in the repository unless the scan report says so. Leave out how the work is split, the parts and who waits for whom, the acceptance checks, tests, internal validation and error handling, and any choice that does not change what they get. If nothing needs confirming, say so in one line.

Put into a review_first part only what the parts that depend on it actually import (shared types, interfaces, the package skeleton); anything only a later part uses belongs to a part of its own. Whenever parts pass a dict or a file between them, list its keys or its format in the spec of the part that produces it. Every acceptance check is one observable behaviour with its concrete rule: no open lists ending in "etc.", no words like reasonable, correct or obvious without the rule they stand for, and the exact command when it depends on running tests.

In a part's spec, describe behaviour that depends on time, dates or state by the results a user can observe, and leave the order of internal steps to the implementer. Still write down to the signature every interface between parts and every function the tests call, even when the plan has one part.

---
