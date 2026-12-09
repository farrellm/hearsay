"""LLM extraction (design.md §6): the mentions found in each transcript, kind by kind.

`provider` is the interface to a model and `hosted` the Claude API behind it; `kinds` holds
each kind's schema, prompt and normalizer; `text` writes a transcript out for the model;
`guard` checks each mention against the transcript; `stage` runs the `extract:<kind>` stages.
"""
