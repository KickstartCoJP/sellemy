# Short stage routing

Codex active; OpenAI API disabled until explicit approval. Text evaluation stages use gpt-6.1-sol by default and upgrade to gpt-6-astra after a counted quality failure. Independent QA remains a separate canonical Codex member/context. Stage-local briefs rotate and compress at token thresholds; quality evaluation remains mandatory. Production scheduler cutover is NOT performed by this change.
