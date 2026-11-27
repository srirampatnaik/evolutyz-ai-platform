# Approval pack: first Blog Writing Agent

For the people who must approve. Nothing here has been approved, and no permission has been granted. The agent cannot write a blog until a Brand Constitution and some company knowledge are approved by people.

## 1. What you are being asked to decide (five questions)
See `docs/brand/questions-for-darahas.md`. In short: the company description, the voice and style, "never name clients" for the demo, which company statistics may be used, and who signs off.

## 2. The Brand Constitution (minimal version)
File: `docs/brand/evolutyz-brand-constitution.minimal.json`. It is a **proposal**: nothing in it is active until a brand reviewer approves it.

| Part | Where it comes from | Status |
|---|---|---|
| Company description and boilerplate | The sentence on the website (word for word) | **Verified fact** |
| Three services, their descriptions and capability lists | Service pages and home page, word for word | **Verified fact** |
| Audience: enterprise platform teams; industries served | Our Story and Industries pages | **Verified fact** |
| Positioning (three points: full-stack engineers, AI-native build, incremental legacy modernization) | Our Story page, near word for word | **Verified fact** |
| Voice: clear, practical, confident but evidence-based, credible to engineers; blog tone | Engineering proposal | **PROPOSED**, needs your yes (question 2) |
| Style: we/you, US English, short sentences, simple structure | Engineering proposal (we/you matches the website) | **PROPOSED** (question 2) |
| Call to action: one, "Get in touch", low pressure | Website wording, engineering rule | **PROPOSED** (question 2) |
| Six cliché words as **warnings** (not blocks) | Engineering proposal | **PROPOSED** (question 2) |
| Never name clients (13 names), never cite client results | Engineering proposal; no client permission on file | **PROPOSED, blocks a draft** (question 3) |
| Blocked until confirmed: "Award Winning", "since 2011", "38 AI systems", "2% attrition", "World's first/largest", "guaranteed results" | Website claims with no source, plus engineering rule | **PROPOSED, blocks a draft** (question 4) |
| Mission, vision, values, approved claims, visual identity | Not on the website | **Left empty on purpose** (nothing invented) |

## 3. The company knowledge the agent may use (evidence set)
Folder: `docs/knowledge/evidence-set/` (6 short documents). Each sentence is a word-for-word quote from the official website's pages; `manifest.json` records, for every sentence, the source page, the source document id, and a fingerprint, so a reviewer can check it. If a quote cannot be found in its source, the set cannot be built.

| Document | What it contains |
|---|---|
| Evolutyz: company overview | Who Evolutyz works with, how its engineers are trained, how it builds, legacy modernization approach, W2 team model |
| Service: Digital Product Engineering | What it is, four capabilities |
| Service: Data & AI Engineering | What it is, four capabilities |
| Service: Quality Engineering & Automation | What it is, four capabilities |
| Evolutyz delivery process | Discovery, Strategy & Design, Development, Launch, Scale, with the activities in each |
| Industries Evolutyz serves | One general sentence for each of five industries |

**Deliberately left out** (`exclusions.md` lists every excluded block): client names, client results and numbers, named executives, testimonials, awards and "firsts", the five company statistics above, statistic labels whose numbers were missing (animated counters), job postings and contact details. The scan of the six documents finds no client names, figures or quotes.

**Please read these sentences yourself.** They are general marketing wording rather than client claims, but they are still claims: "rock-solid reliability at scale", "the highest standards of reliability and compliance", "technology that powers millions of transactions daily", "deliver measurable business impact", and "We hire W2 employees who build careers with us" (company overview).

**Limits:** about 4,000 characters in total. Blogs written only from this set will be general and fairly short. Richer, approved material (the "Golden KB") would improve them; that is a separate decision.

**What happens to the original website pages:** the 27 crawled pages (and their earlier versions) stay exactly as they are, waiting for review, and are not used by the writer. Nothing was deleted or changed.

## 4. How approval works (different people, in this order)
1. Someone loads the documents as an editor (`scripts/demo/load_evidence_set.py --as <editor>`): they start waiting for approval with no marketing permission.
2. A **reviewer** approves the source, then each document, then sets its usage permission (`scripts/demo/review.py sources approve`, `docs approve`, `docs permit ... EXTERNAL_MARKETING_OK` with a written note). Each command asks you to type a confirmation word.
3. The Brand Constitution is loaded by an editor, submitted, and approved by a **different** brand reviewer (`review.py constitution load / submit / approve`).
4. Only then can a person generate a draft. Every draft still waits for a human to approve or reject it. Nothing is published automatically.

If you are unsure about any sentence, do not give `EXTERNAL_MARKETING_OK` to that document; the agent will then simply not use it.
