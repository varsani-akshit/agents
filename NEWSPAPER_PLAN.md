# Alfred, rebuilt as a personal newspaper

Plan agreed 11 Dec 2026. This replaces the stock-advisor direction.

## 1. What Alfred is for

Alfred makes Akshit understand how the world and money work, and keeps him current on the forces that move both. It does this with **one long newspaper every morning**, written for him alone. The paper ties today to the past weeks and lays out what could happen next. Alfred never picks stocks.

It has worked when:
- He reads the paper most mornings and rarely opens another one.
- Its forecasts can be checked, and over the months its record shows whether they were right.
- He can explain where the US, Australia and India stand in their debt, political and geopolitical cycles, and why.

## 2. What he gets

| | |
|---|---|
| **The paper** | Writing starts at 06:30 Melbourne time; the paper is on the site and in his inbox by 07:30. Long, no topic limit, ranked by importance each day. |
| **The wire** | Short updates through the day when something important happens. Optional reading; the next paper absorbs them. |
| **Urgent alerts** | Email, only for events that can't wait until the next paper (war, default, emergency rate move, pandemic declaration). Maybe a few a month. |
| **The side chat** | A panel on the same page: beside the paper on a laptop, sliding up over it on a phone. It knows which story he's reading, so he never leaves the page to ask a question. |
| **Living files** | One page per country and per theme, kept current. The paper links to them; they become the knowledge base. |
| **The forecast ledger** | Every forecast the paper makes, with its odds, signposts and outcome. |

### Sections of the paper (the order changes with each day's ranking)

1. **Front page:** the three to five stories that matter most, each covering what happened, why it matters, what it connects to and what could follow.
2. **The briefing:** everything else worth knowing, one or two lines each.
3. **Power and politics:** order and disorder inside countries (governments, parties, elections, unrest).
4. **The world order:** geopolitics between countries (conflicts, alliances, sanctions, trade).
5. **Money and debt:** central banks, a rates table across major economies, fiscal positions, credit, currencies, what governments are planning.
6. **Markets overnight:** what moved and why, with charts. Analysis only, never a buy or sell call.
7. **Companies:** earnings, profit warnings, lawsuits and regulatory cases, deals, large capital flows.
8. **Technology and discovery:** breakthroughs, new technologies, science that changes the economy.
9. **Planet:** droughts, floods, earthquakes, disease, energy and food supply.
10. **Desks for the US, Australia and India:** the home view for each priority region.
11. **Connections:** links across stories and weeks that a normal reader would miss, each with its evidence.
12. **Futures:** new forecasts, updates to open ones, and ones resolved and scored.
13. **The big picture:** one idea from a framework, taught each day through that day's news (debt cycles, the order/disorder cycle, reserve currencies and so on).
14. **Since yesterday:** what the wire carried, folded into the paper.
15. **Watch list:** the calendar for today and this week: data releases, central bank meetings, elections, earnings.

Stories that haven't changed fold to one line ("unchanged since Tuesday, still watching X") rather than disappearing or being repeated.

## 3. Rules the build follows

1. **Numbers come from code, meaning comes from the model.** This is already Alfred's rule. Every figure in the paper comes from data or a sandbox run, and a verifier checks it against the database.
2. **Every link and forecast shows its evidence and is followed up.** This guards against confident, made-up patterns.
3. **The deadline wins.** At 07:25 the paper ships with whatever is ready. A section that isn't finished is dropped; it never holds up the paper.
4. **We build what gets read.** Reading is measured by section. When something goes unread, we fix it rather than add more.
5. **Advisory only, no stock tickets** (unchanged).

## 4. Architecture

Everything runs on the existing Oracle VM, in the existing Python, Postgres and pgvector stack. The 11-minute stock simulations are switched off, which frees the CPU. No new VM is needed.

```
ALL DAY (exists today; sources widened)
  harvest every 30 min ─ RSS + official releases + GDELT + filings + calendars
  librarian ─ embed · classify by section · extract entities · attach to a STORY THREAD
  quant ─ prices, rates, FRED/IMF data, stats pack
  wire ─ a new event that changes a thread a lot → wire update; past the urgent bar → alert email

NIGHTLY (new)
  connections ─ compare threads (embeddings, shared entities, graph paths,
                lagged correlations between related data series) → candidate links
                → a model judges each and keeps the ones with evidence
  ledger ─ check every open forecast's signposts against the latest data
  files ─ update each country and theme file from that day's threads

06:30 MELBOURNE: THE EDITION RUN (rebuilt from the brief pipeline)
  1 rank      score every thread: size · reach · how new · priority region · market reaction
  2 desks     one researcher per section, run in parallel: reads its threads and files,
              uses web search to fill gaps, runs sandbox analysis and simulations,
              and asks for charts
  3 analysis  scenario simulations (e.g. oil +20% → inflation and rate paths),
              changes in correlation regimes, charts and maps made in code
  4 write     section writers, then one editor-in-chief for the front page,
              Connections and Futures
  5 verify    every number checked against the database
  6 publish   web edition + email (front page and section summaries, charts as images)
  07:25 hard cutoff
```

### Agent architecture: System 1 decides, System 2 thinks

Every step in the pipeline is one of two kinds:
- **A judgement:** relevant or not, which section, how important, same story or new, has this signpost been hit. These go to **Decision-1** (System 1). It returns probabilities, a choice or a score from one output token, for about $0.04 per million input tokens. One call can ask many questions about the same text. Alfred already calls it through `brain/decide.py`.
- **Thinking or writing:** research, analysis, connections, prose. These go to the reasoning models (System 2), and only for what System 1 decided deserves it.

The rules for using System 1:
1. **Code combines the judgements.** Decision-1 answers narrow questions; code turns the answers into ranks, gates and thresholds. "Numbers come from code" still holds.
2. **Uncertain answers escalate.** A yes/no in the 0.35–0.65 band, or a choice under 0.5 confidence, goes to GPT-5.4 mini. Clear answers stay cheap.
3. **Every judgement is logged** with its probabilities in a `judgements` table, so thresholds can be tuned and checked.
4. **A standing audit:** System 2 re-judges 2% of System 1's answers each day, and the agreement rate shows on the status page. If it falls, we change the question's wording before we change models.
5. **System 1 is a role, not a model.** Decision-1 is a legacy version that **retires on 4 Feb 2027**. The `judge` role has a fallback that answers the same typed questions through structured output (GPT-5.4 mini, then Gemini Flash-Lite). A successor model slots in by changing configuration, not code.

Where System 1 makes the call:

| Step | Question(s) | Type |
|---|---|---|
| Gate on arrival, before any embedding or extraction | Does this matter to the paper? Is it opinion or fact? Is it a duplicate of event X? | yes/no, choice |
| Sorting | Which section? Which priority regions does it affect (US, Australia, India)? | choice, yes/no × 3 |
| Threading | Embeddings find the 3 nearest threads; does it belong to one of them or start a new one? | choice |
| Novelty | Does it add new information to its thread, or repeat it? | yes/no |
| Wire and alerts | Does it change the thread materially (→ wire)? Does it clear the urgent bar (→ GPT-5.4 mini confirms → alert)? | yes/no |
| Front-page ranking | For each thread: magnitude, breadth, reach into markets, long-term importance | scores 1–10; code weights and ranks them |
| Forecast ledger | Has signpost X been hit, given today's evidence? | yes/no |
| Connections filter | Is there a plausible causal link between thread A and thread B? Only the survivors go to GPT-5.5 | yes/no |
| Reader memory | What was a chat question: about a fact, a mechanism, a forecast, or the vocabulary? | choice |

System 2, by job:

| Job | Model |
|---|---|
| Summary and entity extraction, only for articles that pass the gate | Llama 4 Maverick, then Gemini Flash |
| Web research for the desks | Gemini Pro with Google Search grounding |
| Desk analysis and drafting | DeepSeek V3.2 |
| Editor-in-chief, Connections, Futures | GPT-5.5 |
| Verifier, wire text, System 1 escalations and audit | GPT-5.4 mini |

### Memory layers

| Layer | What it holds | Status |
|---|---|---|
| Documents and embeddings | every article and release | exists (pgvector) |
| Entity graph | people, countries, companies, and the links between them | exists (`edges`) |
| **Story threads** | a lasting story with its timeline; new articles attach to it | new: this is what lets the paper say "since Tuesday" |
| **Country and theme files** | where each country stands in each cycle, plus key numbers; themes such as AI investment, de-dollarisation, energy transition | new; grows out of `world_model` |
| **Forecast ledger** | each forecast's odds, signposts, outcome and score | new |
| **Reader memory** | what he read, what he skipped, what he asked in chat | new: steers the next paper |

### Sources to add

What exists: central banks (including RBI and RBA), FRED, GDELT, SEC, CFTC, NSE, ASX, Finnhub and about 50 RSS feeds. What to add:
- **General news and geopolitics:** AP, BBC World, Al Jazeera, The Guardian, ABC (Australia), The Hindu or Indian Express.
- **Think tanks:** CFR, Brookings, Chatham House, Lowy Institute, Observer Research Foundation.
- **Official data:** IMF, World Bank, BIS and OECD data APIs, plus treasury auctions.
- **Companies:** Finnhub's earnings calendar, 8-K filings, announcements on NSE and ASX.
- **Technology and science:** arXiv highlights, Nature and Science news.
- **Natural events:** USGS earthquakes, GDACS disaster alerts, WHO outbreak news.

Paywalled papers (the FT, the Economist) come in only as headlines and summaries.

## 5. Models, and where Claude's own products fit

The pipeline runs on **model APIs from the VM**, so the architecture, the prompts and the deadline stay under our control. The router already supports several providers. Proposed roles:

| Role | Model | Why |
|---|---|---|
| Classifying, extracting, attaching articles to threads | Gemini Flash (as now) or Claude Haiku 5.5 | high volume, cheap |
| Embeddings | gemini-embedding (as now) | already in pgvector |
| Section research desks | Claude Sonnet 5.5 with web search, or Gemini Pro with grounding | research, tools, sandbox |
| Editor-in-chief, Connections, Futures | Claude Opus 5.5 | the writing and reasoning he reads every day |
| Side chat | Claude Sonnet 5.5, upgrading to Opus 5.5 for deep questions | fast, keeps context |
| Editorial illustrations (optional) | Gemini image model | a few per paper; charts and maps are drawn in code |

**Budget (agreed 11 Dec 2026): about $150 a month in total, of which the Claude API gets $25–50.**

**Revised 11 Dec 2026: no Anthropic API key.** The API pipeline runs entirely on models already in `.env`, and Claude takes part only through a scheduled task on the Max plan (below).

| Job | Model | Rough cost |
|---|---|---|
| Every judgement (gate, section, thread, novelty, rank scores, signposts, connections filter) | Decision-1 (System 1), escalating to GPT-5.4 mini when uncertain | cents a day |
| Entity extraction | Llama 4 Maverick (as now) | cents a day |
| Embeddings | gemini-embedding (as now). Switching to text-embedding-3 would mean re-embedding the whole corpus, so not worth it. | cents a day |
| Section desks: research and web search | Gemini Pro with Google Search grounding. The Azure models have no web search of their own. | ~$1–1.50 a day |
| Section desks: analysis and drafting | DeepSeek V3.2 | ~$0.50 a day |
| Editor-in-chief, Connections, Futures | GPT-5.5 | ~$1.50 a day |
| Number verifier, wire updates, alerts | GPT-5.4 mini | ~$0.20 a day |
| Side chat | GPT-5.5 for deep questions, GPT-5.4 mini for quick ones | depends on use |

That comes to about $4–5 a day, inside the $150 a month. Each provider gets its own hard cap in code, daily and monthly; when one is hit, the work drops a tier and the paper still ships.

Each provider's spend gets its own hard cap in code, daily and monthly. When a cap is hit, the work drops a tier and the paper still ships. Every call is already priced and written to the database, so the first week shows the real cost.

**Claude scheduled tasks for heavy research** (his offer: on the Max plan, the spend limit is loose). This would be a cloud task starting around 05:00 Melbourne time that does deep reasoning on the day's three biggest threads and posts its notes to an authenticated Alfred endpoint. The 06:30 run uses those notes if they have arrived and skips them if not, so the paper never waits on it. It's planned for after the first paper is stable (end of phase 2), so we can compare papers with and without it.

**Claude scheduled tasks, cloud environments and the Max plan.** They aren't needed for the core paper:
- **Timing isn't guaranteed.** Nothing promises a run at exactly 06:30, but the paper has a hard 07:30 deadline.
- **They draw on the Max limits he already uses heavily.** A heavy day could starve the paper.
- **They can't reach Alfred directly.** A cloud agent can't see the VM's database without a new public write endpoint.
- **Control.** Prompts, sections and verification would live outside our code.

One good later use: a **weekly long read** (Sunday's deep essay on one theme), written by a Claude cloud scheduled task and posted to Alfred through an authenticated endpoint. It isn't time-critical, so it suits a subscription run. That is phase 5 and optional. Anthropic's Managed Agents with scheduled deployments are the API-billed version of the same idea, also worth considering then. The "Claude Duet" product isn't one I can place, so I haven't planned around it.

The VM needs no new connectors or MCP servers.

## 6. What happens to the old Alfred

- **Switched off:** the jobs for advice, retesting, portfolio, the watch beat and the two-hourly story job, plus every simulation. Their tables and data stay where they are, stale.
- **Hidden:** the Ideas, Portfolio, Simulations, Stock, Markets and Charts pages are taken out of navigation and their routes blocked. The code stays, so it can be reactivated.
- **Kept and reused:** ingestion (`ingest/`, `data/`), embeddings and graph (`memory/`), the model router and spend ledger (`brain/router.py`, `brain/spend.py`), the sandbox, the brief pipeline's stages (rebuilt as the edition run), `ask` (rebuilt as the side chat), Resend email, auth, and Trodo tracing.

## 7. Build phases

Each phase is tested locally first, then deployed to the VM in one merge.

| Phase | What lands | He sees |
|---|---|---|
| **0. Switch off** | stock jobs off, pages hidden, scheduler cleaned up | a quieter Alfred |
| **1. Memory core** | story threads, country and theme files, forecast ledger tables, new sources | nothing yet; it collects for a few days |
| **2. First paper** | edition run (rank → desks → write → verify → publish), emailed at 07:30, the core sections | **a real paper every morning** |
| **3. Reader** | new light-mode reading UI (newspaper type, mobile first), side chat, story and thread pages, file pages, reading tracking | the full reading experience |
| **4. Wire and alerts** | intraday wire on the site, urgent-alert bar and email | updates through the day |
| **5. Depth** | nightly connections engine, lagged-correlation tests, forecast scoring, scenario simulations, illustrations, optional weekly long read | Connections, Futures, the big picture |

Phases 0 to 2 come first, so a paper reaches him early and later phases are shaped by what he actually reads. Rough effort: phases 0 to 2 in about three working sessions, phases 3 to 5 in about four more.

## 8. Decisions needed from Akshit

1. ~~Daily budget~~ Decided: about $150 a month in total, with $25–50 of it on the Claude API.
2. ~~Anthropic API key~~ Not needed: Claude only through a scheduled task. **At the end of phase 2** Akshit creates that task from instructions Claude writes, and Alfred gets an authenticated endpoint for it to post to. Optional: the deployment name of Microsoft's "Decision" model.
3. **Email address:** the paper goes to `MIA_EMAIL_TO` unless he names another.
