# scripts/

- Read build history through `build_history.read()` (or `readable()`, `pipeline()`, `last_good_build()`), never with your own query on `.local/build-history.sqlite3`: `read()` is the one place that knows the schema, its older shapes and the opt-out. Turn rows into the pipeline view with `build_pipeline.summarize()`; do not recompute usual times or slow steps elsewhere.
