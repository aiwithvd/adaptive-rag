# References, the curated bundle

This folder is a curated, paraphrased reference layer so the skill can answer the common cases
quickly without a web search every time, while still confirming anything high-stakes against the
live source. It is **not** a copy of the law or the rulings. It is a practitioner's index in your
own words, with citations and canonical URLs so the primary source is always one click away.

Everything in this folder is ingested into the vector store tagged `skill=regulatory-research`
and `source_type=reference`, so retrieval ranks it alongside the crawled official pages.

## How to use it (read in this order)

1. **Start local.** When a question lands in a covered area, the relevant topic file gives the
   legislative basis, the key guidance, the conditions and thresholds, the main cases and the
   risk flags. This is usually enough to draft the answer.
2. **Pull volatile numbers from one place.** Caps, rates and thresholds live in `key-figures.md`,
   not in the topic files. Always read the current value from there.
3. **Verify live when it matters.** Confirm against the canonical official URL when the answer
   turns on a specific figure or rate, the matter is high-value or contentious, a ruling's
   currency is in doubt, or the client could act on the figure. For a conceptual "how does X
   work" the local file alone is fine. The bundle exists to *reduce* searches, not to replace
   judgement about when currency matters.
4. **If it is not covered here, fall back to the full methodology** in `SKILL.md`.

## Why it is built this way

- **Token economy comes from being small and paraphrased.** A large verbatim corpus costs more
  tokens per answer, because the moment the model consults it a huge block loads into context.
  Tight summaries that point to URLs are cheaper and faster.
- **Currency is handled by separating stable mechanics from volatile figures.** How a rule works
  rarely changes and lives in the topic files. The numbers that move every year live only in
  `key-figures.md`. Annual upkeep is one file, not a dozen.
- **Copyright.** Everything here is reworded. Do not reproduce ruling or legislative text
  wholesale; summarise and cite.

## Frontmatter

Each file may carry a `source_url` in YAML frontmatter. The ingester uses it as the citation
target for that file, so a reference chunk can deep-link to the canonical page instead of a
synthetic `skill://` URI.

## Index of files

- `key-figures.md`: volatile caps, rates and thresholds (verify live). **Update yearly.**
- `related-party-loans.md`: an example topic file showing the expected shape.

Add one topic file per recurring question area, following the same structure.
