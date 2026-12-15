# Per-turn chat model selection

Set `DIGITAL_TWIN_DYNAMIC_CHAT_MODELS=true` to enable the picker for an OpenAI-compatible gateway. Use a project-scoped `DIGITAL_TWIN_LLM_BASE_URL` whose `/models` endpoint lists only routes that all visitors to this deployment may use. The feature is off by default for single-model installations.

The browser refreshes the catalog every ten seconds and on reconnection. An unavailable preference remains unselected until the user makes a new choice or the route returns. Health reports the ready default, if one exists. A turn's response records its own model.

Both chat endpoints accept a `model` field in JSON or multipart submissions and also accept the query parameter. If both are present they must agree. Without a selection, the configured default must be ready. The durable work item records the selection. Reusing the same request ID with another model conflicts. Workers recheck availability against a catalog cached for at most one second before invoking the provider.

The gateway must return the selected model ID on successful completions. Streaming responses must confirm the model and finish reason. A mismatched or missing identity fails the turn. Response caches and session hints are isolated from earlier models. Tool use and native thinking require advertised capabilities. Text generation is bounded by the advertised context and output limits and application policy.

Disable the flag to return to the single-model UI. Allow outstanding work to drain before downgrading to a version that does not understand model-bound tasks.
