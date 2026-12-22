"""
scriptgen.py
-----------
Writes the narration with the free Groq model, then makes Python the judge:

  * every line is checked with the video agent's own content rules (a policy hit blocks its render step),
  * numbers must come from the facts (for a comparison: from THAT product's facts only),
  * first person ("I", "my") needs hands_on_notes; "we/our" is never allowed (you are not the brand),
  * keywords the facts do not support are kept out of the title and narration,
  * one repair round goes back to the model with the exact problems; lines that still fail are dropped,
  * the script is fitted to the video agent's length window (lowest-priority lines are cut first).

The model never decides which footage exists, what a number is, or whether a line is allowed.
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import llm
import rules

SECTIONS_SINGLE = ["hook", "context", "overview", "features", "in_use", "limits", "who_for", "who_skip", "verdict"]
SECTIONS_COMPARE = ["hook", "context", "overview", "product_1", "product_2", "product_3", "head_to_head", "who_for", "verdict"]
SOURCES = ("claim", "spec", "handson", "general")


def word_count(text: str) -> int:           # same counter as the video agent (adagent/common.py)
    return len(re.findall(r"[A-Za-z0-9'’\-]+", text))


# ------------------------------------------------------------------ length
def preset_for(project, cfg: dict) -> tuple:
    presets = cfg["length_presets"]
    key = "shorts" if cfg.get("length") == "shorts" else "short" if cfg.get("length") == "short" else ("compare" if project.kind == "compare" else "review")
    return key, presets[key]


def estimate_minutes(segs: list, cfg: dict) -> float:
    """Same formula as the video agent's estimate_minutes, including the automatic sign-off (and the spoken disclosure in full mode)."""
    t = cfg["timing"]
    body = list(segs)
    if t.get("disclosure_mode") == "full" and cfg.get("length") != "shorts":
        n_hook = 0
        for x in body:
            if x["section"] != "hook":
                break
            n_hook += 1
        n_hook = max(1, min(n_hook, 3))
        body = body[:n_hook] + [{"section": "disclosure", "text": "x " * t.get("disclosure_words", 24)}] + body[n_hook:]
    allsegs = body if cfg.get("length") == "shorts" else body + [{"section": "outro", "text": "x " * t.get("outro_words", 22)}]
    words = sum(word_count(x["text"]) for x in allsegs)
    secs = words / (t["wpm"] / 60.0) + len(allsegs) * t["pause_sentence"]
    prev = None
    for x in allsegs:
        if prev and x["section"] != prev:
            secs += t["pause_section"]
        prev = x["section"]
    return (secs + t["lead_in"] + t["tail"]) / 60.0


def target_words(cfg: dict, target_minutes: float, n_sections: int = 8) -> tuple:
    t = cfg["timing"]
    words = 400
    for _ in range(4):
        lines = max(5, int(words / 13))
        secs = target_minutes * 60 - t["lead_in"] - t["tail"] - lines * t["pause_sentence"] - n_sections * t["pause_section"]
        shorts = cfg.get("length") == "shorts"
        words = max(35 if shorts else 55, int(secs * t["wpm"] / 60.0) - (0 if shorts else t.get("outro_words", 22)))
    return words, max(8, int(words / 15))


# ------------------------------------------------------------------ prompts
def _facts_single(f: dict) -> dict:
    return {k: f.get(k) for k in ("product_name", "brand", "short_name", "category", "audience", "manufacturer_claims",
                                  "specs", "hands_on_notes", "pros", "cons", "not_for", "use_cases") if f.get(k)}


def build_context(project) -> dict:
    """Everything the prompt and the validators need, in one place."""
    if project.kind == "single":
        facts_blob = rules.facts_text(project.facts)
        items = {"1": rules.fact_items(project.facts)}
        handson = {"1": len(project.facts["hands_on_notes"])}
    else:
        facts_blob = " \n ".join(rules.facts_text(s.facts) for s in project.products) + " \n " + " ".join(project.facts.get("compare_points", []))
        items = {str(i): rules.fact_items(s.facts) for i, s in enumerate(project.products, 1)}
        handson = {str(i): len(s.facts["hands_on_notes"]) for i, s in enumerate(project.products, 1)}
    kws = project.facts.get("keywords", [])
    usable = [k for k in kws if rules.keyword_supported(k, facts_blob)]
    unusable = [k for k in kws if k not in usable]
    return {"facts_blob": facts_blob, "items": items, "handson": handson, "usable": usable, "unusable": unusable,
            "footage_ids": {f["id"]: f["description"] for f in project.footage + [x for s in project.products for x in s.footage]}}


def build_prompt(project, cfg: dict, ctx: dict, style_text: str, n_words: int, n_lines: int) -> str:
    v = cfg["voice"]
    primary = ctx["usable"][0] if ctx["usable"] else ""
    secondary = ctx["usable"][1: 1 + cfg["keywords"]["secondary_max"]]
    footage = "\n".join(f"{i}: {d}" for i, d in ctx["footage_ids"].items()) or "(none provided: use [] for asset_ids)"
    year = date.today().year
    if project.kind == "single":
        facts = json.dumps(_facts_single(project.facts), ensure_ascii=False, indent=1)
        sections = ("Section order and what each does (use these exact section names):\n"
                    "  hook (2-3 lines): the viewer's everyday problem, in their own words. No greeting. Start in the middle of a thought.\n"
                    "  context (1-3 lines): why the problem matters; general knowledge only.\n"
                    "  overview (2-4 lines): the solution: what this product is and what it is designed to do (attribute the brand's words).\n"
                    "  features (5-10 lines): HOW it works and the practical benefit of each feature, one idea per line, each tied to a fact.\n"
                    "  in_use (2-5 lines): realistic use cases from the facts and hands_on_notes; general use cases only as 'if you...'.\n"
                    "  limits (1-3 lines): honest limits from cons/not_for. Skip only if there is nothing real to say.\n"
                    "  who_for (1-2 lines) and who_skip (1-2 lines, only if not_for or cons support it).\n"
                    "  verdict (2-3 lines): the enthusiastic close: who should take a look and why, tied to facts. No sign-off, no 'link below' line.")
        schema_extra = '"benefits": [{"benefit": "<short>", "fact": "<copied from a FACTS item>"}],'
        rec_hint = "<2-3 sentences: who should take a look and who should skip, tied to facts>"
        prod_rule = ""
    else:
        facts = json.dumps([{"label": lab, **_facts_single(s.facts)} for lab, s in zip(project.labels, project.products)],
                           ensure_ascii=False, indent=1)
        n = len(project.products)
        sections = (f"Section order (use these exact names): hook (2-3 lines: the question a buyer is asking, no greeting), context (what to look for), "
                    f"overview (one line per product: its label and what it is), "
                    + ", ".join(f"product_{i}" for i in range(1, n + 1))
                    + " (each 4-8 lines: key facts, hands-on notes, honest limits, with enthusiasm for what is genuinely good), "
                    "head_to_head (6-12 lines: same-point comparisons, ONLY where EVERY product has a fact for the point), "
                    "who_for (which kind of buyer each product suits), verdict (honest, enthusiastic summary following rule 4).")
        schema_extra = '"comparison_points": [{"point": "<shared comparison point>", "facts": {"1": "<fact from product 1>", "2": "<fact from product 2>"}}],'
        rec_hint = "<neutral recommendation: which type of buyer each product suits; no winner unless PICK_ALLOWED is true>"
        prod_rule = ('\n- Every fact belongs to exactly ONE product. Say the product label whenever you state a product-specific detail; never move or blend facts. '
                     'Compare a point only if EVERY product has a fact for it.'
                     f'\n- PICK_ALLOWED is {str(project.pick_ok).lower()}. '
                     + ('You may say which product you would pick for which need, only tied to a hands_on_note.' if project.pick_ok else
                        'Do NOT pick a winner; say which kind of buyer each product suits. Words like better, best, wins, beats are not allowed.')
                     + '\n- "product" is "1", "2" or "3" for a line about ONE product (its own product_N section always uses that number) and "all" otherwise.')
    if cfg.get("length") == "shorts" and project.kind == "single":
        spoken_name = str(project.facts.get("short_name") or project.facts.get("product_name") or "").strip()
        notes_text = str(project.facts.get("notes") or "").lower()
        product_guard = ""
        if "not a pet-training" in notes_text or "not a pet" in notes_text:
            product_guard = (" PRODUCT-SPECIFIC LIMIT: this is a household door draft stopper with a cat-themed design, "
                             "not a pet product or pet barrier. Never describe it as 'for pets', pet-safe, pet-proof, "
                             "or suitable for use by/with animals. The cat design may appeal to cat lovers, but do not "
                             "turn that design into a pet-suitability claim. If a search keyword contains 'for pets', "
                             "keep that phrase in the title/description only; do not speak it as a product claim.")
        sections = (f"Shorts structure: start immediately with this product name from facts.yaml in the first spoken line: {spoken_name!r}. Use short_name when present; otherwise use product_name. Do NOT expand it to or require the longer full product_name. No hook, intro, context, recap or sign-off. Write 2–5 concise product-feature lines, each with practical benefits or buying reasons. Use only this product's facts. "
                    "IMPORTANT JSON SECTION RULE: put EVERY spoken product-narration segment in section='features'. Do not use overview, hook, context, who_for, who_skip or verdict for product narration. "
                    "Across the COMPLETE Short, cite at least TWO DIFFERENT exact FACTS items (2–5 distinct fact_refs total). A repeated fact counts only once. If one line cannot naturally cover two facts, write another concise narration line. Each narration segment must cite 1–2 exact complete fact items copied verbatim from this product FACTS, accurately described in that line. Do not write a line without fact_refs. "
                    "Any cited fact copied from manufacturer_claims MUST be attributed in the spoken line with wording such as 'the brand says' or 'the listing says'. Do not present a manufacturer claim as independently verified performance. "
                    "Do not turn an intended design into a guaranteed result; avoid unsupported phrases such as 'fits most doors' or 'stays in place even when the door moves'. Explain fit limits only from the facts. "
                    + product_guard +
                    " Do not invent personal testing or first-person experience. Keep the complete spoken script, including CTA, within 30 seconds. No greetings, channel promotion, affiliate promotion, Amazon mentions, prices or unnecessary explanation. "
                    "The final and ONLY spoken CTA must be exactly: 'The link is in the comments.'")
    elif cfg.get("length") == "shorts" and project.kind == "compare":
        sections = ("Shorts structure: start immediately with product one's spoken name from facts.yaml. For each product, use short_name when present; otherwise use product_name. Do NOT expand a short_name to or require the longer full product_name. No intro, context, transitions, recap or sign-off. Include exactly one narration segment for EACH product, in supplied order. Each segment must say that product's chosen spoken name and cover 2–5 distinct, useful, fact-backed features or buying reasons. Never mix facts between products. "
                    "For EACH product segment, return fact_refs containing 2–5 exact, complete fact items copied verbatim from THAT product's FACTS. The narration must accurately describe those referenced facts. Do not invent personal testing or first-person experience. "
                    "Keep the complete spoken script, including CTA, within 30 seconds. No greetings, channel promotion, affiliate promotion, Amazon mentions, prices or repeated points. "
                    "The final and ONLY spoken CTA must be exactly: 'The links are in the comments.' Do not make unsupported head-to-head claims.")
    if project.conf.get("shorts_source_kind") == "list":
        n = len(project.products)
        spoken_names = [str(s.facts.get("short_name") or s.facts.get("product_name") or "").strip() for s in project.products]
        sections = ("Shorts list structure: start immediately with product one; no hook, intro, context, transition, recap or sign-off. Cover EVERY pick in exact supplied order. For each product, use short_name from facts.yaml when present; otherwise use product_name. Do NOT expand a short_name to or require the longer full product_name. Use exactly one concise spoken segment per product, saying its chosen spoken name and 2–5 distinct useful fact-backed features, practical benefits or buying reasons. End with exactly one CTA. "
                    + "Product spoken names in supplied order: " + json.dumps(spoken_names, ensure_ascii=False) + ". "
                    "For EACH product segment, return fact_refs containing 2–5 exact, complete fact items copied verbatim from THAT product's FACTS. The narration must accurately describe those referenced facts. Do not invent personal testing or first-person experience. "
                    "This is a hard 30-second maximum, including the CTA. Aim for a natural 20–30 second read, never over 30 seconds. For a five-product list, aim for about 60–68 spoken words total including the CTA; compress wording, never omit a product or its facts. If all products cannot fit, fail clearly rather than dropping products. "
                    "No greetings, requests to like/share/subscribe/follow, thank-you notes, recap phrases, affiliate disclosures, affiliate URLs, Amazon mentions or promotional callouts. "
                    "The final and ONLY spoken CTA must be exactly: 'The links are in the comments.'")
        schema_extra = '"comparison_points": [],'
        prod_rule = ("\\n- This is a creator-supplied Top-N list with " + str(n) + " products. "
                     "Include EVERY product exactly once and in the exact supplied order. Never truncate to three. "
                     "Treat them as list entries, not a head-to-head test. Use only each product's own facts. "
                     "Do not invent ranks, rank labels, criteria or a winner.")
    seg_product = '"product": "1|2|3|all", ' if project.kind == "compare" else ""
    return f"""You write the narration for an enthusiastic, natural YouTube product video: {project.facts.get('product_name')}.
A human creator reviews every script, an AI voice reads it, and the creator posts it.

STYLE REFERENCE (rhythm and energy only). Words between *asterisks* mark where keywords were placed. Copy the flow
(customer problem -> product solution -> how it works -> practical benefits -> relevant use cases -> enthusiastic close),
the short punchy lines and the warm, conversational American English. NEVER copy its product, claims or facts, and never output asterisks:
-----
{style_text.strip()}
-----

FACTS (the ONLY source of product facts):
{facts}

AVAILABLE FOOTAGE (id: what it shows):
{footage}

KEYWORDS you may use (exact wording; these are phrases viewers search for):
  primary: {primary or '(none)'}
  secondary: {', '.join(secondary) or '(none)'}
KEYWORDS you must NOT use anywhere because the facts do not support them: {', '.join(ctx['unusable']) or '(none)'}
CURRENT YEAR: {year}

{sections}

Write about {n_lines} lines and about {n_words} words in total.

Return ONE JSON object and nothing else:
{{
 "title": "<under 70 characters, starts with or contains the primary keyword, no price, no clickbait>",
 "description_intro": "<2-3 plain sentences describing the video; work in 2-4 keywords; no price>",
 "tags": ["<8-12 relevant tags>"],
 "hashtags": ["<3-5 hashtags like #drafts, no spaces>"],
 "segments": [
  {{"id": 1, "section": "<section name>", {seg_product}"text": "<narration>", "fact_refs": ["<exact fact item copied from this product FACTS>"], "visual": "<what viewers should see>", "onscreen": "", "asset_ids": [], "source": "claim|spec|handson|general", "keywords": ["<keywords used in this line>"], "priority": 1}}
 ],
 {schema_extra}
 "recommendation": "{rec_hint}"
}}
priority: 1 = essential, 2 = useful, 3 = nice to have (cut first if the video runs long).

HARD RULES
- Product facts come ONLY from FACTS. Never invent or infer specs, materials, numbers, features, compatibility, durability or results. If a detail is not in FACTS, do not state it.
- manufacturer_claims are the brand's words: attribute them lightly and naturally ("the brand says", "it's designed to", "according to the listing"). Never present them as your own findings.
- First person ("I", "in my use") ONLY when supported by hands_on_notes. Never "we" or "our": you are not the brand. Without hands_on_notes stay neutral ("if you're someone who...").
- General guidance about the problem or the product category is allowed (source "general") but must not assert anything about THIS product.
- NEVER mention prices, price level (cheap, affordable, budget), saving money, discounts, deals, coupons, star ratings, review counts, what customers or reviewers say, best seller, Amazon's Choice, other retailers, health claims, or guarantees.
- Enthusiasm comes from energy, vivid verbs and short punchy lines, not from hype words. Avoid: game-changer, revolutionary, must-have, life-changing, miracle, perfect for everyone, "in today's video". At most {v['max_exclamations']} exclamation marks in the whole script.
- Do not use absolute promises (airtight, waterproof, instantly, no more, always, never) unless FACTS use that exact claim.
- Each line is 1-3 sentences and {v['min_words_per_line']}-{v['max_words_per_line']} words; mix very short lines with longer ones. Write for the ear: spell out units, no emojis, no markdown, no abbreviations a voice would mispronounce. Use digits only for numbers that appear in FACTS.
- onscreen: at most 4 words and only a fact from FACTS, otherwise "".
- asset_ids: 1-3 ids from AVAILABLE FOOTAGE that match what the line says; [] if none fits. Never describe something the footage does not show.
- visual: one short direction of what the viewer sees (no faces, no prices, no star ratings, no Amazon pages, no other brands).
- Keywords: put the primary keyword in the title and description_intro. For non-Shorts, also use the primary keyword in at least 2 narration lines (one within the first 5 lines) and each secondary keyword in 1-2 relevant lines. For Shorts, keep SEO phrases in the title/description_intro; do NOT force an exact keyword into spoken narration when it is not directly supported by that line's cited fact_refs or would imply unsupported product suitability. For Shorts, use secondary keywords in the description_intro rather than forcing them into narration. Never stuff or let a keyword imply a claim FACTS do not support.
- Do not write an affiliate disclosure, affiliate URL, Amazon Associates mention, or promotional callout in narration, onscreen text or visual directions. Affiliate links/disclosure belong only in the upload description and pinned comment, never inside the video.
- For every Shorts type (single, VS/comparison and list), the ONLY permitted spoken CTA/closing line is exactly the one specified in that type's Shorts structure. Never ask viewers to subscribe, like or share. Never include thank-you messages (including "thank you", "thanks for watching", or similar), recap/sign-off phrases such as "that was the rundown", "that's the rundown", "that's our list", or "that's it". Do not add any other closing words.{prod_rule}
"""


# ------------------------------------------------------------------ validation
def _ask(prompt: str, cfg: dict, temperature: float = 0.6) -> dict:
    last = None
    for _ in range(2):
        try:
            return llm.extract_json(llm.chat(prompt, cfg["llm"]["model"], cfg["llm"].get("max_tokens", 6000), temperature))
        except llm.LLMUnavailable:
            raise
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"model output could not be used after retry: {last}")


def items_for(ctx: dict, prod: str) -> list:
    if prod in ctx["items"]:
        return ctx["items"][prod]
    return [x for it in ctx["items"].values() for x in it]


def _allowed_numbers_text(project, ctx: dict, prod: str) -> str:
    if project.kind == "single" or prod == "all":
        return ctx["facts_blob"]
    return " \n ".join(ctx["items"].get(prod, []))


def section_list(project) -> list:
    if project.kind == "single":
        return SECTIONS_SINGLE
    n = len(project.products)
    return ["hook", "context", "overview"] + [f"product_{i}" for i in range(1, n + 1)] + ["head_to_head", "who_for", "verdict"]


def renumber(segs: list) -> None:
    for i, x in enumerate(segs, 1):
        x["id"] = str(i)


def evidence_items_for(project, product: str = "all") -> list:
    """Return product-specific evidence items, excluding metadata and creator-facing notes."""
    if project.kind == "single":
        facts = project.facts
    else:
        if not product.isdigit() or not 1 <= int(product) <= len(project.products):
            return []
        facts = project.products[int(product) - 1].facts
    keys = ("manufacturer_claims", "specs", "hands_on_notes", "pros", "cons", "not_for", "use_cases")
    return [rules.clean_text(str(item)) for key in keys for item in (facts.get(key) or []) if str(item).strip()]


def shorts_attributed(text: str, facts: dict) -> bool:
    if rules.ATTRIBUTION.search(text):
        return True
    brand = str(facts.get("brand") or "").strip()
    patterns = [r"\b(?:the )?brand\s+(?:says|states|recommends|describes|claims|reports|offers|warrants|advises)\b", r"\blisting(?:'s|’s)\b"]
    if brand:
        patterns.append(r"\b" + re.escape(brand) + r"\s+(?:says|states|recommends|describes|claims|reports|offers|warrants|advises)\b")
    return any(re.search(pattern, text, re.I) for pattern in patterns)


def shorts_text_supported(text: str, refs: list, facts: dict) -> bool:
    """Check a spoken line against the combined cited facts, allowing natural paraphrase."""
    clean = text
    for key in ("product_name", "brand", "short_name", "category"):
        name = str(facts.get(key) or "").strip()
        if name:
            clean = re.sub(re.escape(name), " ", clean, flags=re.I)

    # Attribution is a sourcing cue, not a product feature. Remove it before
    # evidence matching so "the brand says..." and "according to the listing"
    # do not make an otherwise exact paraphrase fail.
    clean = re.sub(
        r"\b(?:the )?brand\s+(?:says|states|claims|describes|reports|recommends)\b|"
        r"\baccording to (?:the )?(?:product )?listing\b|"
        r"\b(?:the )?listing(?:'s|’s)?(?:\s+(?:says|states|claims|describes))?\b",
        " ",
        clean,
        flags=re.I,
    )

    # Evaluate all cited facts together. A single spoken sentence can describe
    # multiple independently verified features (for example, the design AND
    # the draft-blocking function); requiring one fact to cover the whole line
    # incorrectly rejects that natural construction.
    # Natural spoken wording often differs from catalog phrasing. Normalize
    # common, meaning-preserving product-language variants, while retaining a
    # strict requirement that every content term map to cited evidence.
    aliases = {
        "blocks": "block", "blocking": "block", "prevents": "block", "prevent": "block",
        "keeps": "keep", "stays": "stay", "stopping": "stop", "stops": "stop",
        "seals": "seal", "sealing": "seal", "closes": "close",
        "gaps": "gap", "doors": "door", "bugs": "insects", "bug": "insect",
        "warm": "hot", "cool": "cold", "grey": "gray", "weighted": "weight",
        "weighting": "weight", "construction": "build", "designed": "design",
        "fits": "fit", "fitting": "fit", "adds": "add", "added": "add",
        "helps": "help", "helping": "help", "underneath": "under",
        "stopper": "stop", "drafts": "draft",
        "says": "say", "states": "state", "claims": "claim",
        "needs": "need", "needed": "need", "needing": "need",
        "installation": "need", "installing": "need",
        "covers": "cover", "covering": "cover",
    }
    narration_only = {
        "a", "an", "the", "and", "or", "but", "for", "to", "of", "in", "on",
        "at", "by", "with", "from", "as", "it", "its", "this", "that", "these",
        "those", "is", "are", "was", "were", "be", "been", "being", "has", "have",
        "had", "can", "may", "will", "would", "could", "should", "their", "your",
        "you", "who", "if", "while", "like", "also", "just", "really", "very",
        "practical", "cute", "adds", "add", "use", "uses", "look", "looks", "feature", "features",
        "include", "includes", "come", "comes", "acting", "giving", "give",
    }
    def tokens(value):
        result = set()
        for word in rules.words(value):
            if word.endswith("ing") and len(word) > 5:
                word = word[:-3]
                if len(word) > 2 and word[-1] == word[-2]:
                    word = word[:-1]
            elif word.endswith("ed") and len(word) > 4:
                word = word[:-2]
            elif word.endswith("s") and len(word) > 4:
                word = word[:-1]
            result.add(aliases.get(word, word))
        return result - narration_only

    spoken = tokens(clean)
    if not spoken:
        return False
    supported = set()
    for fact in refs:
        supported.update(tokens(str(fact)))
    return spoken <= supported


def shorts_issues(segs: list, project) -> list:
    """Validate final Shorts narration after filtering: product coverage, facts.yaml spoken names and cited facts."""
    issues = []
    if project.kind == "single":
        body = [s for s in segs if s["section"] in {"features", "in_use", "limits"}]
        name = str(project.facts.get("short_name") or project.facts.get("product_name") or "").strip()
        if not body:
            return ["no product narration survived Shorts cleanup"]
        if name and name.casefold() not in body[0]["text"].casefold():
            issues.append("the first spoken product line must contain the product name from facts.yaml (short_name if present, otherwise product_name)")
        refs = []
        for s in body:
            refs.extend(s.get("fact_refs") or [])
            if not s.get("fact_refs"):
                issues.append(f"line [{s['id']}] has no verified fact_refs")
            elif not shorts_text_supported(s["text"], s["fact_refs"], project.facts):
                issues.append(f"line [{s['id']}] is not supported by its cited fact_refs")
        unique = list(dict.fromkeys(refs))
        if not 2 <= len(unique) <= 5:
            issues.append(f"single-product Shorts need 2–5 distinct fact_refs; found {len(unique)}")
    else:
        for i, sub in enumerate(project.products, 1):
            rows = [s for s in segs if s["section"] == f"product_{i}"]
            if len(rows) != 1:
                issues.append(f"product {i} ({sub.facts.get('product_name', sub.name)}) needs exactly one narration segment; found {len(rows)}")
                continue
            row = rows[0]
            name = str(sub.facts.get("short_name") or sub.facts.get("product_name") or "").strip()
            if name and name.casefold() not in row["text"].casefold():
                issues.append(f"product {i} narration must contain its spoken name from facts.yaml (short_name if present, otherwise product_name)")
            refs = list(dict.fromkeys(row.get("fact_refs") or []))
            if not 2 <= len(refs) <= 5:
                issues.append(f"product {i} needs 2–5 distinct fact_refs; found {len(refs)}")
            elif not shorts_text_supported(row["text"], refs, sub.facts):
                issues.append(f"product {i} narration is not supported by its cited fact_refs")
    return issues


def _strip_unsupported_pet_positioning(text: str, facts: dict) -> str:
    """Remove only pet-suitability wording when the source explicitly says this is not a pet product."""
    notes = str(facts.get("notes") or "").lower()
    if "not a pet-training" not in notes and "not a pet" not in notes:
        return text
    # Keep the actual product feature/narration around the SEO phrase. The cat
    # design remains a valid decorative feature; only the unsupported claim
    # that the stopper is FOR pets (or cats/dogs) is removed.
    text = re.sub(
        r"\\s*,?\\s*(?:a\\s+)?door draft stopper for (?:pets|cats and dogs)\\b",
        "",
        text,
        flags=re.I,
    )
    text = re.sub(r"\\bdoor draft stopper for (?:pets|cats and dogs)\\b", "", text, flags=re.I)
    text = re.sub(r"\\bfor pets\\b", "", text, flags=re.I)
    text = re.sub(r"\\s+([,.;:!?])", r"\\1", text)
    text = re.sub(r"([,;:])\\s*([,;:])", r"\\1", text)
    text = re.sub(r"\\s{2,}", " ", text)
    return text.strip(" ,;:-")


def validate_segments(raw: list, project, ctx: dict, cfg: dict) -> list:
    """Clean every line and attach x["fix"] (must be repaired or dropped) and x["warn"] (shown to the creator)."""
    order = {x: i for i, x in enumerate(section_list(project))}
    v = cfg["voice"]
    segs = []
    for s in raw or []:
        if not isinstance(s, dict):
            continue
        section = str(s.get("section", "")).strip().lower()
        text = rules.clean_text(str(s.get("text", "")))
        if cfg.get("length") == "shorts":
            facts_for_pet_guard = project.facts if project.kind == "single" else {}
            if project.kind == "compare":
                raw_product = str(s.get("product", "")).strip()
                if raw_product.isdigit() and 1 <= int(raw_product) <= len(project.products):
                    facts_for_pet_guard = project.products[int(raw_product) - 1].facts
                else:
                    match = re.fullmatch(r"product_(\\d+)", section)
                    if match and 1 <= int(match.group(1)) <= len(project.products):
                        facts_for_pet_guard = project.products[int(match.group(1)) - 1].facts
            text = _strip_unsupported_pet_positioning(text, facts_for_pet_guard)
        # Single-product Shorts use one canonical narration section. Models sometimes
        # label fact-backed product lines "overview" or "who_for"; normalize those
        # valid labels instead of silently deleting the product narration at cleanup.
        if cfg.get("length") == "shorts" and project.kind == "single" and section in {
            "hook", "context", "overview", "features", "in_use", "limits", "who_for", "who_skip"
        }:
            section = "features"
        if section not in order or not text:
            continue
        prod = "all"
        if project.kind == "compare":
            m = re.fullmatch(r"product_(\d+)", section)
            prod = m.group(1) if m else str(s.get("product", "all")).strip().lower()
            if prod not in ["all"] + [str(i) for i in range(1, len(project.products) + 1)]:
                prod = "all"
        fix, warn = [], []
        pol, sty = rules.check_text(text)
        fix += [f"policy: {p}" for p in pol]
        warn += [f"style: {x}" for x in sty]
        if not rules.numbers_ok(text, _allowed_numbers_text(project, ctx, prod)):
            fix.append("contains a number that is not in the facts" + (f" of product {prod}" if prod != "all" else ""))
        if rules.BRAND_VOICE.search(text):
            fix.append("speaks as the brand (we/our/us); you are the creator, not the brand")
        if rules.FIRST_PERSON.search(text):
            if cfg.get("length") == "shorts":
                fix.append("Shorts narration must not claim first-person testing or personal use")
            else:
                if project.kind == "single":
                    has = ctx["handson"]["1"] > 0
                else:
                    has = (ctx["handson"].get(prod, 0) > 0) if prod != "all" else project.pick_ok
                if not has:
                    fix.append("first person without hands_on_notes to support it")
        if project.kind == "compare" and not project.pick_ok and rules.WINNER_WORDS.search(text):
            fix.append("picks a winner but not every product has 3+ hands_on_notes")
        source = s.get("source") if s.get("source") in SOURCES else "general"
        facts_for_segment = project.facts if project.kind == "single" else (project.products[int(prod) - 1].facts if prod.isdigit() else {})
        # A CTA is not product narration. Drop model-supplied CTA lines here;
        # enforce_shorts_cta appends one canonical CTA after product validation.
        if cfg.get("length") == "shorts" and re.search(
            r"\b(?:the )?(?:product )?links? (?:are|is) (?:in|below|down in) (?:the )?(?:comments?|pinned comments?|description|bio)\b",
            text, re.I
        ):
            continue
        fact_refs = []
        if cfg.get("length") == "shorts":
            raw_refs = s.get("fact_refs") if isinstance(s.get("fact_refs"), list) else []
            evidence = evidence_items_for(project, prod)
            for raw_ref in raw_refs:
                ref = rules.clean_text(str(raw_ref))
                exact = next((item for item in evidence if item.casefold() == ref.casefold()), None)
                if exact and exact not in fact_refs:
                    fact_refs.append(exact)
            if len(fact_refs) != len([x for x in raw_refs if str(x).strip()]):
                fix.append("fact_refs must be exact fact items copied from this product's FACTS")
            if not fact_refs:
                fix.append("Shorts narration must cite at least one exact product fact in fact_refs")
            elif not shorts_text_supported(text, fact_refs, project.facts if project.kind == "single" else project.products[int(prod) - 1].facts):
                fix.append("narration is not supported by its cited fact_refs")
        # The model's generic source label is not proof that a fact is a
        # manufacturer marketing claim. In Shorts, attribution is required only
        # when a cited item actually comes from manufacturer_claims (checked below).
        if source == "claim" and cfg.get("length") != "shorts" and not rules.ATTRIBUTION.search(text):
            warn.append("brand claim without attribution (the brand says / designed to)")
        if cfg.get("length") == "shorts":
            manufacturer_claims = {rules.clean_text(str(x)).casefold() for x in (facts_for_segment.get("manufacturer_claims") or [])}
            if any(ref.casefold() in manufacturer_claims for ref in fact_refs) and not shorts_attributed(text, facts_for_segment):
                fix.append("manufacturer_claims fact_refs must be attributed in the spoken line")
            non_name_text = text
            for key in ("product_name", "brand", "short_name"):
                name = str(facts_for_segment.get(key) or "").strip()
                if name:
                    non_name_text = re.sub(re.escape(name), " ", non_name_text, flags=re.I)
            if re.search(r"\bamazon\b|\baffiliate\b|\bcommission\b|qualifying purchases|https?://|www\.", non_name_text, re.I):
                fix.append("spoken Shorts narration must not contain Amazon mentions, affiliate disclosures or URLs")
        low = text.lower()
        for a in rules.ABSOLUTES:
            if a in low and a not in ctx["facts_blob"].lower():
                if cfg.get("length") == "shorts" and a not in " ".join(fact_refs).lower():
                    fix.append(f"uses unsupported absolute wording '{a}'")
                else:
                    warn.append(f"absolute wording '{a}' is not in the facts")
        for u in ctx["unusable"]:
            if rules.count_phrase(text, u):
                fix.append(f"uses the keyword '{u}', which the facts do not support")
        wc = word_count(text)
        if wc > v["max_words_per_line"] + 6:
            warn.append(f"long line ({wc} words)")
        if wc < v["min_words_per_line"]:
            warn.append(f"very short line ({wc} words)")

        onscreen = rules.clean_text(str(s.get("onscreen", "")))
        if onscreen and (len(onscreen.split()) > 4 or not rules.supported_by(onscreen, items_for(ctx, prod), 0.8)):
            onscreen = ""
        ids = []
        for a in s.get("asset_ids") or []:
            a = str(a).strip().upper()
            if a not in ctx["footage_ids"]:
                continue
            if project.kind == "compare" and prod != "all" and not (a.startswith(f"P{prod}-") or a.startswith("X-")):
                continue
            ids.append(a)
        try:
            pr = int(s.get("priority", 2))
        except (TypeError, ValueError):
            pr = 2
        segs.append({"id": "", "section": section, "product": prod, "text": text, "onscreen": onscreen,
                     "asset_ids": ids[:3], "source": source, "priority": min(3, max(1, pr)),
                     "visual": rules.clean_text(str(s.get("visual", "")))[:200],
                     "keywords": [str(k) for k in (s.get("keywords") or [])][:6], "fact_refs": fact_refs, "fix": fix, "warn": warn})
    segs.sort(key=lambda x: order[x["section"]])          # canonical section order, stable inside a section
    renumber(segs)
    return segs


def keyword_issues(segs: list, title: str, intro: str, ctx: dict, cfg: dict) -> tuple:
    """Placement report + list of problems the model can fix."""
    primary = ctx["usable"][0] if ctx["usable"] else ""
    secondary = ctx["usable"][1: 1 + cfg["keywords"]["secondary_max"]]
    rep, issues = [], []
    for role, kws in (("primary", [primary] if primary else []), ("secondary", secondary)):
        for k in kws:
            lines = [s["id"] for s in segs if rules.count_phrase(s["text"], k)]
            total = sum(rules.count_phrase(s["text"], k) for s in segs)
            in_title, in_intro = bool(rules.count_phrase(title, k)), bool(rules.count_phrase(intro, k))
            early = any(int(i) <= 5 for i in lines)
            rep.append({"keyword": k, "role": role, "narration_count": total, "lines": lines, "in_title": in_title,
                        "in_intro": in_intro, "in_first_5_lines": early})
            if role == "primary":
                if cfg.get("length") != "shorts":
                    if total < 2:
                        issues.append(f"use the primary keyword '{k}' in at least 2 narration lines (found {total})")
                    if not early:
                        issues.append(f"put the primary keyword '{k}' in one of the first 5 lines")
                    if total > 4:
                        issues.append(f"the primary keyword '{k}' appears {total} times; keep it to 4 or fewer")
                if not in_title:
                    issues.append(f"the title must contain the primary keyword '{k}'")
                if not in_intro:
                    issues.append(f"the description_intro must contain the primary keyword '{k}'")
            else:
                if cfg.get("length") == "shorts":
                    if not in_intro:
                        issues.append(f"work the secondary keyword '{k}' into the Shorts description_intro")
                else:
                    if total < 1:
                        issues.append(f"work the secondary keyword '{k}' into one relevant line")
                    if total > 2:
                        issues.append(f"the secondary keyword '{k}' appears {total} times; keep it to 2 or fewer")
    return rep, issues


def title_problems(title: str, intro: str, ctx: dict) -> list:
    out = []
    if not title or len(title) > 70:
        out.append(f"title must be 1-70 characters (now {len(title or '')})")
    for label, t in (("title", title), ("description_intro", intro)):
        pol, _ = rules.check_text(t or "")
        out += [f"{label} breaks a content rule: {p}" for p in pol]
        for u in ctx["unusable"]:
            if rules.count_phrase(t or "", u):
                out.append(f"{label} uses the keyword '{u}', which the facts do not support")
        nums = {n for n in rules.numbers_in(t or "") if not re.fullmatch(r"20\d\d", n)}
        if nums and not nums <= rules.numbers_in(ctx["facts_blob"]):
            out.append(f"{label} contains a number that is not in the facts")
    return out


def clean_tags(tags: list, ctx: dict) -> list:
    out, seen = [], set()
    for t in tags or []:
        t = rules.clean_text(str(t)).lower().lstrip("#")
        if not t or len(t) > 40 or t in seen or rules.check_text(t)[0]:
            continue
        if any(rules.count_phrase(t, u) for u in ctx["unusable"]):
            continue
        seen.add(t)
        out.append(t)
    for k in ctx["usable"]:                     # top up with supported keywords
        if len(out) >= 8:
            break
        if k.lower() not in seen:
            seen.add(k.lower())
            out.append(k.lower())
    bounded, total = [], 0
    for tag in out:
        cost = len(tag) + (2 if bounded else 0)
        if total + cost > 500:
            break
        bounded.append(tag)
        total += cost
    return bounded[:12]


def clean_hashtags(tags: list, ctx: dict) -> list:
    out, seen = [], set()
    for t in tags or []:
        t = "#" + re.sub(r"[^A-Za-z0-9]", "", str(t))
        if len(t) < 3 or len(t) > 30 or t.lower() in seen:
            continue
        if rules.check_text(t[1:])[0] or any(rules.count_phrase(re.sub(r"(?<!^)([A-Z])", r" \1", t[1:]), u) for u in ctx["unusable"]):
            continue
        seen.add(t.lower())
        out.append(t)
    if len(out) < 3:
        for k in ctx["usable"]:
            h = "#" + "".join(w.capitalize() for w in re.findall(r"[A-Za-z0-9]+", k))[:28]
            if len(h) >= 3 and h.lower() not in seen:
                seen.add(h.lower())
                out.append(h)
            if len(out) >= 3:
                break
    return out[:5]


def limit_exclamations(segs: list, limit: int) -> int:
    n, changed = 0, 0
    for s in segs:
        out = []
        for ch in s["text"]:
            if ch == "!":
                n += 1
                if n > limit:
                    ch = "."
                    changed += 1
            out.append(ch)
        s["text"] = "".join(out).replace("..", ".")
    return changed


def fit_length(segs: list, cfg: dict, lo: float, hi: float) -> tuple:
    """Cut priority-3 then priority-2 lines (never the first hook line or the last verdict line) until under the maximum."""
    cut, segs = [], list(segs)
    for pr in (3, 2):
        while estimate_minutes(segs, cfg) > (hi if cfg.get("length") == "shorts" else hi - 0.1):
            last_verdict = next((x for x in reversed(segs) if x["section"] == "verdict"), None)
            cands = [x for x in segs if x["priority"] == pr and x is not segs[0] and x is not last_verdict]
            if not cands:
                break
            victim = cands[-1] if pr == 3 else cands[len(cands) // 2]
            segs.remove(victim)
            cut.append(victim)
    return segs, cut


# ------------------------------------------------------------------ top level
def validate_extras(raw: dict, project, ctx: dict) -> dict:
    out = {"benefits": [], "comparison_points": [], "recommendation": None}
    allitems = [x for it in ctx["items"].values() for x in it]
    if project.kind == "single":
        for b in raw.get("benefits") or []:
            ben, fact = rules.clean_text(str(b.get("benefit", ""))), rules.clean_text(str(b.get("fact", "")))
            if ben and fact and rules.supported_by(fact, allitems, 0.8) and not rules.check_text(ben)[0]:
                out["benefits"].append({"benefit": ben[:160], "fact": fact[:200]})
    else:
        n = len(project.products)
        for c in raw.get("comparison_points") or []:
            facts = c.get("facts") if isinstance(c.get("facts"), dict) else {}
            pt = rules.clean_text(str(c.get("point", "")))
            if not pt or any(str(i) not in facts for i in range(1, n + 1)):
                continue
            row = {}
            for i in range(1, n + 1):
                t = rules.clean_text(str(facts[str(i)]))
                if not rules.supported_by(t, ctx["items"][str(i)], 0.8):
                    row = None
                    break
                row[str(i)] = t[:200]
            if row:
                out["comparison_points"].append({"point": pt[:120], "facts": row})
    rec = rules.clean_text(str(raw.get("recommendation") or ""))
    if rec:
        pol, _ = rules.check_text(rec)
        bad_winner = project.kind == "compare" and not project.pick_ok and rules.WINNER_WORDS.search(rec)
        if pol or bad_winner or rules.BRAND_VOICE.search(rec) or not rules.numbers_ok(rec, ctx["facts_blob"]):
            out["rec_dropped"] = True
        else:
            out["recommendation"] = rec[:500]
    return out



def enforce_shorts_cta(segs: list, project) -> list:
    """Keep product narration, remove prohibited sign-offs, and append one deterministic CTA."""
    cta = "The link is in the comments." if project.kind == "single" else "The links are in the comments."
    banned = re.compile(
        r"\bsubscribe\b|\bfollow\b|"
        r"\bplease\s+(?:like|share)\b|"
        r"\b(?:like|share)\s+(?:(?:the|this|our)\s+)?(?:video|channel|short)\b|"
        r"\bgive\s+(?:the\s+)?(?:video|short)\s+a\s+like\b|"
        r"\bthanks?\s+for\s+watching\b|\bthank\s+you(?:\s+for\s+watching)?\b|"
        r"\bthat(?:'s| is| was) (?:the )?rundown\b|"
        r"\bthat(?:'s| is| was) (?:our )?list\b|"
        r"\bthat(?:'s| is| was) the roundup\b|\bthat(?:'s| is) it\b|\bthat(?:'s| is) all\b",
        re.I,
    )
    cta_pattern = re.compile(
        r"\b(?:the )?(?:product )?links? (?:are|is) (?:in|below|down in) (?:the )?(?:comments?|pinned comments?|description|bio)\b|"
        r"\b(?:check|see|look at) (?:the )?(?:comments?|pinned comments?|description|bio)(?:\s+(?:for|to find)\s+(?:the )?links?)?\b|"
        r"\b(?:the )?links? (?:are|is) below\b|"
        r"\b(?:product )?links? (?:below|in the description|in the pinned comment)\b|"
        r"\b(?:product )?links? (?:in the )?(?:comments?|pinned comments?|description)\b",
        re.I,
    )
    kept = [x for x in segs if not banned.search(x["text"]) and not cta_pattern.search(x["text"])]
    if project.kind == "compare":
        kept = [x for x in kept if re.fullmatch(r"product_\d+", x["section"])]
    else:
        kept = [x for x in kept if x["section"] in {"features", "in_use", "limits"}]
    kept.append({
        "id": "", "section": "verdict", "product": "all", "text": cta,
        "onscreen": "", "asset_ids": [], "source": "general", "priority": 1,
        "visual": "", "keywords": [], "fact_refs": [], "fix": [], "warn": [],
    })
    kept.sort(key=lambda x: section_list(project).index(x["section"]))
    renumber(kept)
    return kept


def make_script(project, cfg: dict, style_text: str) -> dict:
    ctx = build_context(project)
    key, preset = preset_for(project, cfg)
    lo, hi, target = preset["min_minutes"], preset["max_minutes"], preset["target_minutes"]
    if cfg.get("length") == "shorts":
        # Shorts use tighter gaps; this leaves room for full product names and 2 facts per pick.
        cfg["timing"].update({"lead_in": 0.20, "tail": 2.00, "pause_sentence": 0.12, "pause_section": 0.04})
        lo, hi, target = 0.10, 0.50, 0.42
    n_words, n_lines = target_words(cfg, target)
    if cfg.get("length") == "shorts" and project.kind == "compare":
        n_words = max(n_words, 12 * len(project.products) + 8)
        n_lines = len(project.products) + 1
    elif cfg.get("length") == "shorts":
        n_words = max(n_words, 38)
        n_lines = 5
    notes = []
    prompt = build_prompt(project, cfg, ctx, style_text, n_words, n_lines)
    raw = _ask(prompt, cfg)
    segs = validate_segments(raw.get("segments"), project, ctx, cfg)
    title = rules.clean_text(str(raw.get("title", "")))
    intro = rules.clean_text(str(raw.get("description_intro", "")))

    # ---- up to two repair rounds; a repair must reduce hard failures
    def validation_issues(candidate, candidate_segs):
        fixes = [f"line [{x['id']}] ({x['text'][:60]}...): " + "; ".join(x["fix"]) for x in candidate_segs if x["fix"]]
        candidate_title = rules.clean_text(str(candidate.get("title", "")))
        candidate_intro = rules.clean_text(str(candidate.get("description_intro", "")))
        _, kissues = keyword_issues(candidate_segs, candidate_title, candidate_intro, ctx, cfg)
        tissues = title_problems(candidate_title, candidate_intro, ctx)
        present = {x["section"] for x in candidate_segs}
        structure = shorts_issues(candidate_segs, project) if cfg.get("length") == "shorts" else [
            f"missing section '{x}'" for x in ("hook", "verdict") if x not in present
        ]
        return fixes + kissues + tissues + structure

    def validation_score(candidate_segs):
        hard = sum(1 for x in candidate_segs if x["fix"])
        structural = len(shorts_issues(candidate_segs, project)) if cfg.get("length") == "shorts" else 0
        return hard + structural

    issues = validation_issues(raw, segs)
    for repair_round in range(2):
        if not issues:
            break
        feedback = "\\n- ".join(issues)
        evidence_note = ""
        if cfg.get("length") == "shorts" and project.kind == "single":
            evidence_note = ("\\nEVIDENCE REPAIR REQUIREMENT: the COMPLETE Short must cite 2–5 DISTINCT exact fact items TOTAL, "
                             "never 6 or more. Each narration line must cite only 1–2 exact facts that directly support that line. "
                             "Remove redundant references rather than adding more facts. Choose only from this product evidence list:\\n- "
                             + "\\n- ".join(evidence_items_for(project, "1")) + "\\n")
        repair = (f"{prompt}\\n\\nYOUR PREVIOUS ANSWER:\\n{json.dumps(raw, ensure_ascii=False)}\\n\\n"
                  f"REPAIR ROUND {repair_round + 1}: fix EVERY listed hard failure. Preserve valid narration and all hard rules. "
                  f"For a single-product Short, the complete script must contain 2–5 DISTINCT fact_refs TOTAL; "
                  f"count unique fact_refs across every narration segment, not per line. Six is a failure. "
                  f"Do not add facts or duplicate references to reach the minimum. Return the COMPLETE corrected JSON:\\n- {feedback}"
                  f"{evidence_note}\\n")
        try:
            repaired = _ask(repair, cfg, 0.2)
            repaired_segs = validate_segments(repaired.get("segments"), project, ctx, cfg)
            if repaired_segs and validation_score(repaired_segs) < validation_score(segs):
                raw, segs = repaired, repaired_segs
                title = rules.clean_text(str(raw.get("title", ""))) or title
                intro = rules.clean_text(str(raw.get("description_intro", ""))) or intro
                issues = validation_issues(raw, segs)
            else:
                notes.append(f"Repair round {repair_round + 1} did not reduce hard validation failures; the safer draft was retained.")
        except llm.LLMUnavailable:
            raise
        except Exception as e:  # noqa: BLE001
            notes.append(f"Repair round {repair_round + 1} failed: {e}")

    # ---- lines that still break a hard rule are removed, never shipped
    dropped = [{"text": x["text"], "why": x["fix"]} for x in segs if x["fix"]]
    segs = [x for x in segs if not x["fix"]]
    if dropped:
        notes.append(f"{len(dropped)} line(s) still broke a hard rule after the repair round and were removed: "
                     + "; ".join(f"'{d['text'][:50]}...' ({', '.join(d['why'])})" for d in dropped))
    if cfg.get("length") == "shorts":
        segs = enforce_shorts_cta(segs, project)
        issues = shorts_issues(segs, project)
        cta = "The link is in the comments." if project.kind == "single" else "The links are in the comments."
        ctas = [x for x in segs if x["text"] == cta]
        if issues or len(ctas) != 1 or not segs or segs[-1]["text"] != cta:
            detail = "; ".join(issues) if issues else "the final script does not contain exactly one final comments CTA"
            if "no product narration survived Shorts cleanup" in detail:
                rejected = [
                    f"{x['text'][:100]!r} => {', '.join(reason for reason in (x.get('why') or []) if reason) or 'line was flagged for removal but no validator reason was recorded'}"
                    for x in dropped
                ]
                detail += ". Rejected narration diagnostics: " + (" | ".join(rejected) if rejected else "model returned no usable narration segments")
            raise RuntimeError("Shorts quality gate failed after cleanup: " + detail + ". No incomplete script was exported.")
    if not segs:
        raise RuntimeError("no usable lines were left after the checks")
    renumber(segs)

    if not title:
        title = str(project.facts.get("product_name", ""))[:70]
        notes.append("The model gave no title, so the product name is used. Write a better one.")
    for t in title_problems(title, intro, ctx):
        notes.append(f"Title/description problem left unresolved: {t}")

    changed = limit_exclamations(segs, cfg["voice"]["max_exclamations"])
    if changed:
        notes.append(f"{changed} extra exclamation mark(s) became full stops (limit {cfg['voice']['max_exclamations']}).")

    # ---- the video agent's length window
    est, cut = estimate_minutes(segs, cfg), []
    if cfg.get("length") == "shorts":
        if est > hi:
            raise RuntimeError(f"Shorts script estimates at {est:.2f} minutes, above the 30-second maximum. Shorten wording without removing any product or required facts.")
        if project.kind == "compare":
            required = [f"product_{i}" for i in range(1, len(project.products) + 1)]
            present = [s["section"] for s in segs if s["section"].startswith("product_")]
            if present != required:
                raise RuntimeError("Shorts must contain every product exactly once and in the supplied order.")
    elif est > hi - 0.1:
        segs, cut = fit_length(segs, cfg, lo, hi)
        renumber(segs)
        notes.append(f"Script was {est:.1f} min; {len(cut)} low-priority line(s) were cut toward the {hi} minute limit.")
        est = estimate_minutes(segs, cfg)
        if est > hi:
            notes.append(f"Essential lines still estimate at {est:.1f} min, above the {hi} minute maximum. Add fewer facts to the script or choose a longer preset; essential lines were preserved.")
    if est < lo + 0.1:
        more = int((lo + 0.2 - est) * 60 * cfg["timing"]["wpm"] / 60)
        notes.append(f"Script is about {est:.1f} min and the video agent's '{key}' length needs at least {lo}. Add about {more} words "
                     "by adding facts or hands_on_notes to facts.yaml and rerunning, or choose a different length.")

    kw_report, kw_left = keyword_issues(segs, title, intro, ctx, cfg)
    extras = validate_extras(raw, project, ctx)
    if extras.pop("rec_dropped", False):
        notes.append("The model's recommendation broke a rule (price, winner, brand voice or an unsupported number) and was dropped.")
    return {
        "title": title, "description_intro": intro, "tags": clean_tags(raw.get("tags"), ctx),
        "hashtags": clean_hashtags(raw.get("hashtags"), ctx),
        "angle": "problem_solution" if project.kind == "single" else "comparison",
        "segments": segs, "keyword_report": kw_report, "keyword_issues": kw_left,
        "unusable_keywords": ctx["unusable"], "usable_keywords": ctx["usable"], "extras": extras,
        "estimated_minutes": round(est, 1), "length_key": key, "length_window": [lo, hi],
        "cut": [{"id": c["id"], "text": c["text"]} for c in cut], "dropped": dropped, "notes": notes,
    }
