# Blog Writing Agent: handover (what is done, what the keys unlock, how to demo)

Status on 2026-11-26: **all engineering that does not need real keys or real human approvals is done and tested. The real generation workflow has NOT been verified yet, so this is not "100% ready".**

## 1. Settings to add when the keys arrive (your own `.env`; nothing here is committed)
Copy from `docs/ai-providers.env.example`. The minimum:

```
LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=<key>
ANTHROPIC_MODEL=claude-sonnet-5-5
IMAGE_PROVIDER=openai
OPENAI_API_KEY=<key>
OPENAI_IMAGE_MODEL=gpt-image-2.5-flare
```
Rules built into the code: the provider is chosen only by `LLM_PROVIDER` / `IMAGE_PROVIDER`; a missing key is an error, never a switch to another provider; keys are read only by the backend container, never logged, never returned by any API, never sent to the frontend. After editing `.env`, nothing else is needed for the **demo** (a fresh demo container reads it), but the backend image must be rebuilt once because it gained the Anthropic and OpenAI SDKs (`scripts/compose.sh build backend`, after the code is committed).

## 2. Recommended models and estimated cost (verified against the providers' own documentation on 2026-11-27: Anthropic model overview, structured-outputs, effort and error pages; OpenAI OpenAPI spec, image-generation guide and pricing page)
| Job | Model | Price | Estimate |
|---|---|---|---|
| Outline, article, regeneration | `claude-sonnet-5-5` | $2 in / $10 out per million tokens | about **$0.05 to $0.10 per draft** (2 calls, roughly 7K tokens in and 3K to 5K out including thinking); a regeneration about $0.03 |
| Cheaper text option | `claude-haiku-5-5` | $0.10 / $0.50 per million | under $0.01 per draft, lower writing quality |
| Higher-quality text option | `claude-opus-5-5` | $4 / $20 per million | about double Sonnet |
| Images | `gpt-image-2.5-flare` at 1536x864, quality medium | about $30 per million image output tokens | roughly **$0.02 to $0.06 per image**; quality `high` is several times more |

A typical demo draft with two images is therefore about **$0.10 to $0.25**; twenty drafts on a demo day stay under about $5. These are estimates: every draft records its real token use (History panel, "Model use so far"). Set a monthly spend limit in both provider consoles before the first call. Note: OpenAI may require the organization to be **verified** before it allows GPT image models; the app shows that message if so. `gpt-image-1` and DALL-E are retired.

## 3. Simple startup procedure
```
scripts/compose.sh build backend            # once, after the code is committed
scripts/demo/demo.sh start                  # isolated API 127.0.0.1:8099 (dev login only here) + frontend 127.0.0.1:3100
open http://127.0.0.1:3100/blog
scripts/demo/demo.sh status                 # also proves the normal backend still rejects dev headers
python3 scripts/demo/preflight.py --check-image   # read-only: says exactly what is still missing; makes no provider call
scripts/demo/demo.sh stop
```
The green box at the top of the Blog Writer says whether it is ready and exactly what is missing (key, Brand Constitution, approved knowledge). Use the identity bar to switch between an editor and a reviewer.

## 4. Human steps that remain (nobody can skip these)
Replace the example names (`erin`, `rhea`, `alice`, `rita`) with real people. An editor and a reviewer of the same item must be different people. Each approve/permit asks you to type a confirmation word at a terminal.

```
# A. The evidence set (an editor loads, a different reviewer approves)
python3 scripts/demo/load_evidence_set.py --dry-run                      # shows exactly what will be loaded
python3 scripts/demo/load_evidence_set.py --as erin                      # type LOAD; source and 6 documents start PENDING / UNDETERMINED
python3 scripts/demo/review.py sources list                             # note the new source id
python3 scripts/demo/review.py sources approve <source-id> --as rhea --comment "Derived from the official site; quotes verified"
python3 scripts/demo/review.py docs list                                # current documents; the six derived ones are the new ones
python3 scripts/demo/review.py docs show <document-id>                  # read each one first
python3 scripts/demo/review.py docs approve <document-id> --as rhea --comment "Reviewed"
python3 scripts/demo/review.py docs permit <document-id> EXTERNAL_MARKETING_OK --as rhea --note "General company information from the public site; no client material"

# B. The Brand Constitution (an editor loads and submits, a DIFFERENT brand reviewer approves)
python3 scripts/demo/review.py constitution load docs/brand/evolutyz-brand-constitution.minimal.json --as alice
python3 scripts/demo/review.py constitution check <constitution-id>
python3 scripts/demo/review.py constitution submit <constitution-id> --as alice
python3 scripts/demo/review.py constitution approve <constitution-id> --as rita --comment "Confirmed with Darahas"
```
Darahas's five answers (`docs/brand/questions-for-darahas.md`) come first; if any answer changes a rule, edit the JSON before loading. Details: `docs/APPROVAL-PACK.md`. The evidence manifest records, for every quote, the source document id, version (current or earlier), chunk index and fingerprint in this development database; `scripts/demo/build_evidence_set.py` re-verifies them and fails if anything no longer matches.

## 5. Controlled real-generation test (after the keys and approvals)
Preconditions: spend limits set at both providers; `preflight.py` says READY; section 4 done. Run it with `python3 scripts/demo/real_validation.py --as <editor> --with-image` (typed `SPEND` required).
Call bounds, honestly: normally 3 text calls and 1 image; up to 6 text calls if the model's answer needs the one-per-step repair; plus SDK retries after timeouts or overload (the demo sets `LLM_MAX_RETRIES=1`; use `DEMO_LLM_MAX_RETRIES=0 scripts/demo/demo.sh start` for the strictest bound). Hard ceiling for the text calls is about $0.50 at Sonnet prices (6 calls x 8,000 output tokens); the script stops if recorded text cost passes `--max-usd` (default $0.50), checked after the draft and again after the regeneration, before any image.
1. **Smoke:** one draft, topic "How enterprise teams modernize legacy platforms with AI", audience "VP Engineering", a two-sentence brief. Pass when: it finishes in under about 90 seconds; has a title, intro, 3 to 5 sections, conclusion; every citation opens a company page; no client name or statistic appears; Content checks has no serious warning; History shows real token use.
2. **Quality read:** a person reads it against the Brand Constitution (tone, we/you, no clichés, one call to action).
3. **Regenerate once** with feedback ("shorter introduction"); confirm the earlier version appears under Earlier versions.
4. **One image:** generate the hero image; confirm it previews, contains no text or logos, and shows the real provider and model.
5. **Failure checks (cheap):** set a wrong model name in the demo's environment and confirm the clear "unknown model" message; confirm a request with an unapproved topic gives "no approved knowledge".
6. **Review and export:** approve as a reviewer with a comment; download Markdown and HTML; confirm nothing is published anywhere.
Stop and report if any pass condition fails or spend is above expectation. Record token use and cost in the readiness checklist below.

## 6. Five-minute demonstration script
| Time | Say / do |
|---|---|
| 0:00 | "The agent writes only from material Evolutyz has approved, in Evolutyz's approved voice, and a person approves every draft; nothing is published." Show the green readiness box: approved constitution, approved knowledge, models. |
| 0:45 | New draft: topic, audience, a short brief. Click Generate (one click; a second click is refused). While it works, point at the timer. |
| 1:45 | Show the draft: title, outline, article. Open **Sources**: each claim links to the approved company page and the quoted passage. Show Content checks (none), and that no client is named. |
| 2:45 | Edit a sentence, save: note it is flagged for the reviewer. Regenerate with feedback ("shorter introduction"); open Earlier versions. |
| 3:30 | Generate the hero image; show the preview and that it says which provider and model made it. |
| 4:00 | Switch to the reviewer identity: write a comment, approve. Show the "approved, not published" banner. Export Markdown. |
| 4:45 | "Nothing leaves the system without a person; every number you saw is recorded." Close. |
Fallback if a provider is down: show the readiness error message (it names the problem) and an already approved draft from the real test run. Never present scripted/mock output as real.

## 7. MVP readiness checklist
| Item | Status |
|---|---|
| Governed retrieval, drafting, validation, review workflow, export, history | **Done, tested** (1000+ tests; scratch-database workflow 46 of 46 checks) |
| Direct Anthropic text and OpenAI image clients, typed errors, no key leakage, no provider fallback | **Done, tested with mocked providers only** |
| UI: form, readiness, outline, article, citations, edit, regenerate, images, history, review, export, mobile | **Done, exercised in a real browser against a scratch stack** |
| Migration 0011 on the development database | **Done** |
| Backend image rebuilt with the new SDKs | **Pending** (needs the commit) |
| API keys configured | **Blocked** on keys |
| Brand Constitution approved | **Blocked** on Darahas and a second reviewer |
| Evidence set loaded and approved, permissions decided | **Blocked** on human reviewers |
| One real generation + image verified end to end | **Not done** (needs all of the above) |
| Spend limits set at both providers | **Pending** (you) |
| Real authentication for the UI | **Not in scope**; the demo uses the localhost dev login only |
