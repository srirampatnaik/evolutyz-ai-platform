# Evolutyz AI Studio: final UX direction (pre-deployment polish)

## What the reference products teach (from their own documentation; vendor claims, not verified by us)
| Product | Pattern worth borrowing | How it fits us |
|---|---|---|
| **Jasper** (Jasper IQ, Agents, Canvas) | One brand-intelligence layer (voice, knowledge, audiences, style) that feeds every agent and the canvas. Starter guidance is small: one voice, two audiences, five knowledge items. | The **Company Brain** page is organised exactly by those ideas (who we are, services, audiences, voice, guidelines, sources) and every agent card points back to it. |
| **WRITER** | An agent library on top of a shared knowledge layer; builders vs. users. | The **AI agents** page: one active agent, planned ones clearly dashed and non-interactive, the Brain drawn above them. |
| **Copy.ai** | Infobase / brand voice are referenced automatically in workflows: no re-typing context. | The composer applies company context automatically; the only inputs are topic, audience, brief and visuals. |
| **Claude artifacts / ChatGPT canvas** | The document opens in its own space with refinement beside it, selection-level edits. | The **Writing Studio** keeps the article as a full-width editorial document with a refine / evidence / images / review side panel (a bottom sheet on phones). |
| **ChatGPT / Notion** | One prominent "new" action, recent work in the sidebar, very little chrome. | Sidebar: Create new, Home, AI agents, Company Brain, My content, Recent work, Feedback. Administration lives in the account menu. |

## Problems found in the hosted rehearsal (all fixed)
1. Early Access notice was a solid teal bar: now a slim neutral strip (full sentence on wide screens, short label on phones).
2. Company Brain (hosted) was a raw rules dump with `[TO CONFIRM]` text: now human sections, "To confirm" and "Missing" tags, flag-something per section, technical details collapsed.
3. "People & access" sat in the main navigation, and a LinkedIn "Soon" row crowded it: both removed from the sidebar (account menu / Agents page).
4. An administrator without a content role saw red errors: now a calm "your account does not include content access yet" note.
5. Marketing users would have had to create a password: replaced by a private single-use access link and one **Continue** button.
6. Composer showed jargon ("2 writing-model calls", "administrator has not set a cost estimate") and two bordered status boxes: now one quiet line plus a plain sentence.
7. Home mixed platform status with navigation: now a greeting, one primary action, four idea starters, recent work, Blog Writer and Brain side by side.

## Information architecture
Home (greeting, create, starters, recent) · Create new (Blog Writer composer → generation → Writing Studio) · AI agents (one live, four planned) · Company Brain · My content (library) · Feedback · account menu (sign out, manage access for administrators).

## Kept from the approved earlier UI
Visual tokens, Wordmark, composer layout, generation job page (real stages only), Writing Studio typography and panels, library cards, toasts, reduced-motion handling. No new animation dependency was added.


## Screens (final pass, mocked providers, local rehearsal)
Captured in `docs/ux/screens/`: 00 sign-in, 01 home, 02 AI agents, 03 Company Brain, 04 Blog Writer, 05 feedback dialog, 06 My content, 07 People & access. The access page, generation journey, Writing Studio and 390 px phone layouts were also inspected in the browser.
