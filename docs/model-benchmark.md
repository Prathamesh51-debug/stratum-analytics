# Comparing GPT-6 Luna and Claude Haiku 5.5

Keep both API keys in `backend/.env.benchmark` on your computer. Copy
`backend/.env.benchmark.example` if the file does not exist. The filled file is
excluded from Git. Do not put keys into the frontend, a report, or a chat message.
The benchmark reads this file separately and does not replace the app's model.

From the project root, prepare the documents and questions without any API calls:

```powershell
Set-Location backend
..\.venv\Scripts\python.exe -m benchmarks.compare_models
```

After adding keys, run the complete paid comparison:

```powershell
..\.venv\Scripts\python.exe -m benchmarks.compare_models --run --limit 100 --max-usd 3
```

This asks each model the same 100 questions: ten task families across ten distinct
synthetic PDFs covering retail, rides, inventory, support, logistics, subscriptions,
energy, marketing, manufacturing, and hospitality. The controlled PDF tables are
extracted with pypdf, verified against their source, and loaded into an isolated
temporary DatasetStore. Both models receive the same extracted document text,
system instructions, existing app tools, seven-call limit, and 1,300 output-token
limit per call. Both use the same native JSON response schema. Thinking is disabled
on both. This is not native PDF upload support,
OCR, arbitrary table extraction, or evidence about confidential/customer documents.

Questions test record counts, missing data, duplicates, mean, median, maximum,
threshold filtering, regional sums, monthly sums, and chart evidence. Numerical
references use independent Python arithmetic rather than the app's calculation
functions. Tool evidence and structured output are checked automatically; answer
correctness, clarity, omissions, and unsupported claims still need human review.
Tool-evidence scores must not be described as overall analytical accuracy.

Results are saved after every question under `.run/model-benchmark/<timestamp>/`:
PDFs, extracted CSVs, source hashes, 100 questions and references, full tool traces,
answers, token usage, timings, and a Markdown summary. This directory is ignored
by Git. Partial runs remain identifiable by completed counts and stop reasons.

Standard short-prompt rates used for both models are $0.10/M input and $0.50/M
output, checked December 16, 2026. Each question may make several calls. Cost is
estimated from reported usage; invoice totals can differ. The combined $3 stop
threshold is checked between questions, not a guaranteed provider-side spending
cap. Failed requests may omit usage. Paid retries are disabled; HTTP errors stop
that provider rather than repeatedly consuming quota. An eight-second pause
reduces bursts but cannot guarantee compliance with your account's token limits.

Completed answers can be resumed without being charged for them again:

```powershell
..\.venv\Scripts\python.exe -m benchmarks.compare_models --run --resume-directory D:\EDA-Agent\.run\model-benchmark\YOUR_RUN_TIMESTAMP
```

Resume requires the same benchmark version and models. Different configurations
must be run separately; pilot results are not merged into the final comparison.

Sources:
- https://developers.openai.com/api/docs/models/gpt-6-luna
- https://www.anthropic.com/claude/haiku
