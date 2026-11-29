# Evolutyz Brand Constitution: DRAFT v1 (not approved, not submitted, not loaded into the database)

Machine-readable twin: `evolutyz-brand-constitution.draft.json` (validates against `ConstitutionCreate`). To load it as a DRAFT: `POST /api/v1/brand/constitutions` as a `brand_editor`; approval then needs a different `brand_reviewer`.

Built only from the official website crawl (5 pages cited). Anything prefixed **[TO CONFIRM]** is wording or an observation taken from the website that the brand owner must confirm. Empty fields are unknown and were not guessed.

## What the website verifies (as the company's own published statements)
- Name Evolutyz; website evolutyz.com; Naperville, IL; "Building Intelligent Products Since 2011"; descriptor "AI & Product Engineering Partner".
- Three services with listed capabilities, a five-step process (Discovery, Strategy & Design, Development, Launch, Scale), five industries (Automotive, Education, Financial Services, QSR, Retail & CPG; healthcare mentioned).
- Audience: enterprise platform teams needing legacy modernization plus AI integration.

## Unknown / must be supplied by Evolutyz (not on the website)
1. Legal name; approved boilerplate; the one preferred descriptor ("AI and Product Engineering partner" vs "AI & Product Engineering Partner").
2. Vision, mission, values.
3. Priority target industries, buyer personas (titles, pains, objections), competitors / competitive context.
4. Brand voice rules: tone per content type (blog, LinkedIn, email), reading level, point of view, spelling (US assumed), formatting rules.
5. Banned phrases, banned CTAs, approved CTAs, CTA placement rules.
6. Approved claims with a source for each. None were approved: company statistics ("38 AI systems in production", "2% vs 18% attrition", "7-8 year partnerships", "Award Winning") have no stated source.
7. Policy for naming clients, quoting client executives and publishing client metrics (the draft proposes `requires_legal_review`; the website's own figures conflict, see `docs/knowledge/website-inventory.md` section 6).
8. Visual identity (colours, fonts, logo rules, image style): the website's logo and image URLs were captured in page metadata but no rules exist.
9. Product scope: "EZine" appears as an "AI Solution Spotlight"; confirm whether it needs its own product-scope constitution.
