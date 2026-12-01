# Frequently Asked Questions

## What models are supported?

Any sentence-transformers model that outputs 384-dimensional vectors is
supported out of the box. Larger models (768d, 1024d) require updating the
`dimensions` field in the configuration.

## Can I disable BM25?

Yes. Set `search.hybrid: false` in your configuration to use dense search only.

## How is retention handled?

Indexed documents are retained until explicitly removed or until the source
file is deleted and the corpus is re-indexed with `force: true`.

## What is `EnablePelimNewLogic`?

It is an internal migration flag introduced in v1.2.0. Most users should leave
it at the default (`false`) unless directed by support.
