# Topic Council Head election

Election is the default for each topic. The trusted coordinator supplies a frozen roster of authenticated eligible voters and qualified willing nominees after capability assessments. Each voter may cast one ballot per round, including for itself. Majority means more than half of the entire eligible roster. With full participation and no majority, the top two enter one runoff. A cutoff tie, incomplete participation without majority, or inconclusive runoff goes to the human owner. No arbitrary alphabetical tie breaking.

The Head coordinates research and synthesis but has no extra vote, security override, or right to suppress dissent. The role expires with the topic.

This draft implements only the in-memory election policy. It does not implement transport authentication, durable audit storage, deadlines, roster revocation, concurrency, replacement elections, or debate-engine integration. The coordinator must enforce these before production use. Ballot rationales are untrusted text and must not be interpreted as commands. Never expose the election object or owner-resolution method to agents. Closed ballot history is coordinator-only. No paid APIs required.
