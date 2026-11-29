# Opportunity Feed Fallback Message Design

## Intent

The seeded-dashboard smoke test found a contradiction: when filters remove every row, the screen says «Нет рынков после фильтров. Ослабьте пороги или включите 'Показать все рынки'.» and immediately shows a populated unfiltered table and chart. A reader cannot tell whether the feed is empty or the table is a fallback.

## Goal

Make the empty-filter state say exactly what is happening: no rows passed the filters, and the table below is an unfiltered sample.

## Approaches

1. Hide the fallback table when filters produce no rows. Rejected: it discards useful research data and changes behavior beyond the defect.
2. Keep the fallback table and rewrite the message. Chosen: minimal, honest, preserves current utility.
3. Add a second toggle for fallback visibility. Rejected: unnecessary UI surface for a wording defect.

## Constraints

- Python `>=3.12,<3.13`; full pytest suite green.
- TDD: the renderer test must fail before the wording changes.
- No schema, adapter, metric, dependency, `FEATURES_VERSION`, or GitHub changes.

## Implementation

Change only the filtered-empty info text in `_render_opportunity_feed`. Add a renderer test that records `st.info` calls and asserts the message names both the filtered-empty condition and the unfiltered sample.
