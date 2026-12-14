# Changelog

## 0.5.0 - 2026-12-14

- Add a WorkBuddy host-model semantic review queue for complete, same-post text misses; the package itself still has no model API or runtime dependency.
- Require high-confidence decisions to reference an observed comment on the assigned post, and reject number, unit, negation, product-name, cross-post, and stale second-pass conflicts.
- Preserve local image, payout, and capture rules after a semantic text match; add regression coverage for true near-matches and unsafe overrides.

## 0.4.11 - 2026-12-14

- Store already-compressed image media in the exported XLSX without a second deflate pass. This keeps image bytes unchanged and reduces export time; archive size may increase slightly.
- Regression coverage confirms image payloads remain intact and XML members remain deflated.

## 0.4.10 - 2026-11-26

- Treat reply-location markers such as `回复序号2` as relationship instructions, not comment bodies.
- Classify a row with an empty reply body and an attached image as image-only, using the source single-image rate.
- Keep directive-only rows with no body or image visible as invalid input instead of silently dropping or matching them.
