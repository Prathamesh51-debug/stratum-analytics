# GPT-6 Luna integration

The app now defaults to `gpt-6-luna`. Set `OPENAI_MODEL=gpt-6-luna` on the Render
backend and provide `OPENAI_API_KEY` as a backend secret. The frontend never
receives the API key. The header displays the configured model; `/api/health`
reports its name without implying that a paid provider request has been made.

The app retains Chat Completions and its registered Python tools. Luna requires
`reasoning_effort="none"` for tool calling on this endpoint. Each response uses
the same strict JSON schema verified in the model benchmark. Calls remain bounded
at seven per question with 1,300 completion tokens per call; an individual reply
cannot request more than twenty tool executions. No reasoning tokens are requested.

Provider rate limits return HTTP 429 with Retry-After, timeouts return 504, and
connection failures return 503. Truncation and refusal produce an actionable
failure instead of appearing as successful analysis. Invalid tool arguments are
returned to the model as errors. Provider response bodies and credentials are not
included in these user-facing errors.

The prompt focuses replies on the requested facts and discourages unrequested
counts, invented missing-value numbers, and unsupported claims that no cleaning
is needed. This is not a guarantee against narrative errors: tool calculations
and the model's written explanation must still be distinguished.

Compatibility reference:
https://developers.openai.com/api/docs/models/gpt-6-luna
